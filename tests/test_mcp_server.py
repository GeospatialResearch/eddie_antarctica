# -*- coding: utf-8 -*-
# Copyright © 2021-2026 Geospatial Research Institute Toi Hangarau
# LICENSE: https://github.com/GeospatialResearch/eddie_antarctica/blob/master/LICENSE
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.


"""Tests for the MCP adapter: catalog checks, the point query it builds, and WPS parsing and runs. No network."""
import importlib
import io
import json
import os
import pathlib
import sys
import threading
import time
import types
from typing import Dict, Iterator, List
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit

import pytest
import pywps
from mcp.server.mcpserver.exceptions import ToolError
from werkzeug.test import Client

# The core EnvVariable that mcp_server extends reads every env var as it is imported; these have no default.
for name in ["DATA_DIR_GEOSERVER", "POSTGRES_HOST", "POSTGRES_PASSWORD"]:
    os.environ.setdefault(name, "unused")

from eddie_antarctica import mcp_server, wms_point  # noqa: E402
from eddie_antarctica.sea_ice.model import sic_to_nc  # noqa: E402
from tests.test_sea_ice.test_model.test_sic_to_nc import encoded_forecast, model_inputs  # noqa: E402

PUBLIC = "http://localhost:5000"
INTERNAL = "http://backend:5000"
CATALOG_URL = "http://terria_map:3001/init/catalog.json"
TIMELINE_ID = "Sea ice forecast/Sea ice forecast timeline"
# Terria's catalog as served: terriajs/entrypoint.sh substitutes $BACKEND_URL before Terria reads it.
SERVED_CATALOG = (pathlib.Path(__file__).parents[1] / "terriajs" / "catalog.json").read_text(encoding="utf-8") \
    .replace("$BACKEND_URL", PUBLIC).replace("$GEOSERVER_URL", "http://localhost:8088")
CORE_CATALOG = {"catalog": [{"type": "group", "name": "Static Files", "members": [
    {"type": "wms", "name": "Graticule_15", "url": "http://localhost:8088/geoserver/static_files/wms"}]}]}

# Trimmed from PyWPS 4.7.0 answers for the real sea_ice_forecast process, as core namespaces it.
CAPABILITIES = b"""<wps:Capabilities xmlns:wps="http://www.opengis.net/wps/1.0.0"
    xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
  <wps:ProcessOfferings><wps:Process wps:processVersion="None">
    <ows:Identifier>antarctica.sea_ice_forecast</ows:Identifier>
    <ows:Title>Sea ice concentration forecast</ows:Title>
    <ows:Abstract>Map one week of the 8-week sea ice concentration forecast.</ows:Abstract>
    <ows:Metadata xlink:title="read" xlink:type="simple" xlink:role="urn:eddie:agent-effects" />
  </wps:Process></wps:ProcessOfferings></wps:Capabilities>"""
# Effects each canned process declares; an identifier not listed declares only "read".
EFFECTS = {"unreviewed": [], "publisher": ["read", "publishes"]}


def description(identifier: str, effects: List[str]) -> bytes:
    """Answer DescribeProcess for one process with the given declared effects."""
    metadata = "".join(f'<ows:Metadata xlink:title="{effect}" xlink:type="simple" '
                       'xlink:role="urn:eddie:agent-effects" />' for effect in effects)
    return f"""<wps:ProcessDescriptions xmlns:wps="http://www.opengis.net/wps/1.0.0"
    xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink"><ProcessDescription>
  <ows:Identifier>{identifier}</ows:Identifier><ows:Title>Sea ice concentration forecast</ows:Title>
  <ows:Abstract>Map one week.</ows:Abstract>{metadata}
  <DataInputs>
    <Input minOccurs="1" maxOccurs="1"><ows:Identifier>week</ows:Identifier><ows:Title>Forecast week (1-8)</ows:Title>
      <LiteralData><ows:DataType ows:reference="http://www.w3.org/TR/xmlschema-2/#integer">integer</ows:DataType>
      <ows:AllowedValues><ows:Value>1</ows:Value><ows:Value>8</ows:Value></ows:AllowedValues>
      <DefaultValue>8</DefaultValue></LiteralData></Input>
    <Input minOccurs="1" maxOccurs="1"><ows:Identifier>display</ows:Identifier><ows:Title>Display</ows:Title>
      <LiteralData><ows:DataType>string</ows:DataType>
      <ows:AllowedValues><ows:Value>Raw 1° cells</ows:Value><ows:Value>Smoothed</ows:Value></ows:AllowedValues>
      <DefaultValue>Raw 1° cells</DefaultValue></LiteralData></Input>
    <Input minOccurs="1" maxOccurs="1"><ows:Identifier>note</ows:Identifier><ows:Title>Note</ows:Title>
      <LiteralData><ows:DataType>string</ows:DataType><ows:AnyValue/></LiteralData></Input>
    <Input minOccurs="0" maxOccurs="1"><ows:Identifier>days</ows:Identifier><ows:Title>Days</ows:Title>
      <LiteralData><ows:DataType>integer</ows:DataType><ows:AllowedValues><ows:Range ows:rangeClosure="closed">
        <ows:MinimumValue>1</ows:MinimumValue><ows:MaximumValue>8</ows:MaximumValue></ows:Range></ows:AllowedValues>
      </LiteralData></Input>
    <Input minOccurs="0" maxOccurs="1"><ows:Identifier>depth</ows:Identifier><ows:Title>Depth</ows:Title>
      <LiteralData><ows:DataType>float</ows:DataType><ows:AllowedValues><ows:Range ows:rangeClosure="closed">
        <ows:MinimumValue>0.5</ows:MinimumValue><ows:MaximumValue>2.5</ows:MaximumValue></ows:Range></ows:AllowedValues>
      </LiteralData></Input>
  </DataInputs></ProcessDescription></wps:ProcessDescriptions>""".encode("utf-8")


# PyWPS 4.7.0's answers to Execute: a run that returned a catalog item, and one whose handler raised.
EXECUTED = b"""<wps:ExecuteResponse xmlns:wps="http://www.opengis.net/wps/1.0.0"
    xmlns:ows="http://www.opengis.net/ows/1.1">
  <wps:Status><wps:ProcessSucceeded>PyWPS Process finished</wps:ProcessSucceeded></wps:Status>
  <wps:ProcessOutputs><wps:Output><ows:Identifier>seaIceForecast</ows:Identifier><wps:Data>
    <wps:ComplexData mimeType="application/vnd.terriajs.catalog-member+json"><![CDATA[{"type": "wms",
      "layers": "sic_forecast_week1_raw"}]]></wps:ComplexData>
  </wps:Data></wps:Output></wps:ProcessOutputs></wps:ExecuteResponse>"""
FAILED = b"""<wps:ExecuteResponse xmlns:wps="http://www.opengis.net/wps/1.0.0"
    xmlns:ows="http://www.opengis.net/ows/1.1">
  <wps:Status><wps:ProcessFailed><wps:ExceptionReport>
    <ows:Exception exceptionCode="NoApplicableCode" locator="None">
      <ows:ExceptionText>Process failed, please check server error log</ows:ExceptionText></ows:Exception>
  </wps:ExceptionReport></wps:ProcessFailed></wps:Status></wps:ExecuteResponse>"""
# PyWPS 4.7.0's 400 answer to an Execute it refuses.
REFUSED = b"""<?xml version="1.0" encoding="UTF-8"?>
<!-- PyWPS 4.7.0 -->
<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xsi:schemaLocation="http://www.opengis.net/ows/1.1 http://schemas.opengis.net/ows/1.1.0/owsExceptionReport.xsd"
  version="1.0.0">
    <ows:Exception exceptionCode="InvalidParameterValue" locator="" >
        <ows:ExceptionText>Input data not valid using mode 1</ows:ExceptionText>
    </ows:Exception>
</ows:ExceptionReport>"""


@pytest.fixture(name="calls")
def fake_backend(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Serve both init files, WPS and the chart from memory, recording every URL the adapter fetches."""
    calls: List[str] = []
    answers: Dict[str, bytes] = {
        CATALOG_URL: SERVED_CATALOG.encode("utf-8"),
        f"{INTERNAL}/terria-catalog.json": json.dumps(CORE_CATALOG).encode("utf-8"),
    }

    def get(url: str, timeout: float) -> bytes:  # pylint: disable=unused-argument
        calls.append(url)
        if url in answers:
            return answers[url]
        query = dict(parse_qsl(urlsplit(url).query))
        if query.get("request") == "GetCapabilities":
            return CAPABILITIES
        if query.get("request") == "DescribeProcess":
            # Like PyWPS, a list of identifiers is answered with the first one first.
            return description(query["identifier"].split(",")[0], EFFECTS.get(query["identifier"], ["read"]))
        if query.get("request") == "Execute":
            return EXECUTED
        return b"date,value\n2026-12-01,0.5\n"

    monkeypatch.setattr(mcp_server.EnvVariable, "PUBLIC_BACKEND_URL", PUBLIC)
    monkeypatch.setattr(mcp_server.EnvVariable, "INTERNAL_BACKEND_URL", INTERNAL)
    monkeypatch.setattr(mcp_server.EnvVariable, "CATALOG_URL", CATALOG_URL)
    monkeypatch.setattr(mcp_server.EnvVariable, "QUERY_ROUTES", {"/sea-ice-forecast-timeseries"})
    monkeypatch.setattr(mcp_server, "_get", get)
    monkeypatch.setattr(mcp_server, "_queries_disabled", threading.Event())
    monkeypatch.setattr(mcp_server, "_runs", {})
    monkeypatch.setattr(mcp_server, "CATALOG", mcp_server.load_catalog())
    calls.clear()
    return calls


def catalog_entry(item_id: str) -> dict:
    """Find one item in list_catalog's answer."""
    return next(entry for entry in mcp_server.list_catalog() if entry["id"] == item_id)


def test_catalog_marks_only_the_timeline_queryable(calls: List[str]) -> None:
    """Both init files are listed; only the proven timeline route is queryable, each refusal has a reason."""
    assert catalog_entry(TIMELINE_ID)["queryable"] is True
    hillshade = catalog_entry("Antarctic Data Layers/Hillshade: REMA 32 m, Ross Sea")
    assert hillshade["queryable"] is False and hillshade["reason"]
    # The ice thickness click route waits for its own policy and test.
    ice = catalog_entry("Antarctic Data Layers/Ice Sheet Model Output - Ice Thickness 9.5 ka (Lowry et al. 2024)")
    assert ice["queryable"] is False
    # Core's autoserved groups come from the second init file.
    assert catalog_entry("Static Files/Graticule_15")["queryable"] is False
    assert not calls


def test_duplicate_item_ids_across_init_files_stop_start_up(calls: List[str],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """An item ID present in both init files is ambiguous, so loading refuses."""
    doubled = {"catalog": [{"type": "group", "name": "Sea ice forecast", "members": [
        {"type": "wms", "name": "Sea ice forecast timeline"}]}]}
    real_get = mcp_server._get  # pylint: disable=protected-access

    def get(url: str, timeout: float) -> bytes:
        if url.endswith("/terria-catalog.json"):
            return json.dumps(doubled).encode("utf-8")
        return real_get(url, timeout)

    monkeypatch.setattr(mcp_server, "_get", get)
    with pytest.raises(ValueError, match="Sea ice forecast timeline"):
        mcp_server.load_catalog()
    assert calls == [CATALOG_URL]


@pytest.mark.parametrize("click_url", [
    "http://evil.example/sea-ice-forecast-timeseries",
    "http://localhost:3001/sea-ice-forecast-timeseries",  # another port on the public host
    "https://localhost:5000/sea-ice-forecast-timeseries",
    "http://localhost:5000/wps",
    "http://localhost:5000/ice-timeseries/thk",
    "http://localhost:5000/sea-ice-forecast-timeseries/",
    "http://localhost:5000/x/../sea-ice-forecast-timeseries",
    "http://localhost:5000/%2Fsea-ice-forecast-timeseries",
    "http://localhost:5000/sea-ice-forecast-timeseries%2F..%2Fwps",
    "http://user:pw@localhost:5000/sea-ice-forecast-timeseries",
    "http://localhost:5000/sea-ice-forecast-timeseries#x",
    "http://localhost:5000/sea-ice-forecast-timeseries?request=x",
    "http://localhost:5000/sea-ice-forecast-timeseries?",
    "http://@localhost:5000/sea-ice-forecast-timeseries",
    "http://local\thost:5000/sea-ice-forecast-timeseries",
    "http://localhost:5000/sea-ice-forecast-time\nseries",
    "http://localhost:05000/sea-ice-forecast-timeseries",
])
def test_doctored_click_urls_are_not_queryable(click_url: str) -> None:
    """Only the public backend origin plus an exact allowlisted route passes."""
    with pytest.raises(ValueError):
        mcp_server.approved_route(click_url, PUBLIC, {"/sea-ice-forecast-timeseries"})


def test_public_path_prefix_matches_at_a_segment_boundary() -> None:
    """Behind an ingress the backend sits under /api; /apix is a different path."""
    routes = {"/sea-ice-forecast-timeseries"}
    public = "https://twin.example/api"
    assert mcp_server.approved_route(f"{public}/sea-ice-forecast-timeseries", public, routes) \
        == "/sea-ice-forecast-timeseries"
    for url in ["https://twin.example/apix/sea-ice-forecast-timeseries",
                "https://twin.example/sea-ice-forecast-timeseries"]:
        with pytest.raises(ValueError):
            mcp_server.approved_route(url, public, routes)


def test_catalog_parameters_outside_the_allowlist_make_an_item_not_queryable() -> None:
    """Item-supplied keys other than interpolations/timeline, or unknown values, are refused."""
    item = {"type": "wms", "getFeatureInfoUrl": f"{PUBLIC}/sea-ice-forecast-timeseries",
            "getFeatureInfoFormat": {"format": "text/csv", "type": "text"}}
    routes = {"/sea-ice-forecast-timeseries"}
    assert mcp_server.why_not_queryable(item, PUBLIC, routes) is None
    for params in [{"bbox": "0,0,1,1"}, {"interpolations": "bicubic"}, {"timeline": "yes"}, {"timeline": ["true"]},
                   None]:
        assert mcp_server.why_not_queryable({**item, "getFeatureInfoParameters": params}, PUBLIC, routes)
    assert mcp_server.why_not_queryable({**item, "getFeatureInfoUrl": None}, PUBLIC, routes)
    # A bare format string is not Terria's format object.
    assert mcp_server.why_not_queryable({**item, "getFeatureInfoFormat": "text/csv"}, PUBLIC, routes)


def test_query_point_asks_the_internal_route_for_exactly_that_point(calls: List[str]) -> None:
    """The request goes to the internal backend, keeps the catalog's chart keys and decodes back to the point."""
    assert mcp_server.query_point(TIMELINE_ID, 170.25, -76.5) == "date,value\n2026-12-01,0.5\n"
    (url,) = calls
    assert url.startswith(f"{INTERNAL}/sea-ice-forecast-timeseries?")
    params = dict(parse_qsl(urlsplit(url).query))
    assert params["interpolations"] == "bilinear" and params["timeline"] == "true"
    assert wms_point.point_from_get_feature_info(params) == pytest.approx((170.25, -76.5), abs=1e-9)


def test_longitude_wraps_and_latitude_is_checked(calls: List[str]) -> None:
    """Lon 190 is the same place as -170; an impossible latitude is refused before any request."""
    mcp_server.query_point(TIMELINE_ID, 190, -70)
    mcp_server.query_point(TIMELINE_ID, -170, -70)
    assert calls[0] == calls[1]
    for lon, lat in [(0, -91), (float("nan"), -70), (float("inf"), -70)]:
        with pytest.raises(ToolError):
            mcp_server.query_point(TIMELINE_ID, lon, lat)
    assert len(calls) == 2


def test_unqueryable_or_unknown_items_send_no_request(calls: List[str]) -> None:
    """The REMA hillshade has no click URL; an unknown ID is not in the catalog."""
    for item_id in ["Antarctic Data Layers/Hillshade: REMA 32 m, Ross Sea", "No such layer"]:
        with pytest.raises(ToolError):
            mcp_server.query_point(item_id, 170, -76)
    assert not calls


def test_second_concurrent_query_is_busy(calls: List[str]) -> None:
    """Only one chart query is outstanding at a time."""
    with mcp_server._query_lock:  # pylint: disable=protected-access
        with pytest.raises(ToolError, match="busy"):
            mcp_server.query_point(TIMELINE_ID, 170, -76)
    assert not calls


def test_a_timeout_disables_point_queries_until_restart(calls: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A timed-out chart may leave Celery work running, so later queries are refused without a request."""
    def slow(url: str, timeout: float) -> bytes:
        calls.append(url)
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(mcp_server, "_get", slow)
    with pytest.raises(ToolError, match="timed out"):
        mcp_server.query_point(TIMELINE_ID, 170, -76)
    with pytest.raises(ToolError, match="off after a timeout"):
        mcp_server.query_point(TIMELINE_ID, 170, -76)
    assert len(calls) == 1


def test_list_processes_reads_get_capabilities(calls: List[str]) -> None:
    """Every WPS process is listed by its namespaced identifier."""
    assert mcp_server.list_processes() == [{
        "identifier": "antarctica.sea_ice_forecast", "title": "Sea ice concentration forecast",
        "abstract": "Map one week of the 8-week sea ice concentration forecast.", "effects": ["read"],
        "auto_run": True}]
    assert calls == [f"{INTERNAL}/wps?service=WPS&version=1.0.0&request=GetCapabilities"]


def test_describe_process_treats_inputs_with_defaults_as_optional(calls: List[str]) -> None:
    """Inputs PyWPS fills from a DefaultValue are optional, though it reports minOccurs=1."""
    described = mcp_server.describe_process("antarctica.sea_ice_forecast")
    assert described["effects"] == ["read"] and described["auto_run"] is True
    week, display, note, days, _depth = described["inputs"]
    assert days["allowed_values"] == ["1..8"] and days["required"] is False
    assert week == {"identifier": "week", "title": "Forecast week (1-8)", "data_type": "integer",
                    "allowed_values": ["1", "8"], "default": "8", "required": False}
    assert display["allowed_values"] == ["Raw 1° cells", "Smoothed"] and display["required"] is False
    assert note["required"] is True and note["allowed_values"] is None and note["default"] is None
    (url,) = calls
    assert dict(parse_qsl(urlsplit(url).query))["identifier"] == "antarctica.sea_ice_forecast"


def test_backend_errors_and_redirects_reach_the_agent_as_tool_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 400 carries the backend's own message; a redirect is never followed."""
    for code, body in [(400, b"Unknown process nope"), (302, b""), (400, REFUSED)]:
        def answer(url: str, timeout: float, status: int = code, text: bytes = body) -> None:
            raise HTTPError(url, status, "", {}, io.BytesIO(text))

        monkeypatch.setattr(mcp_server._OPENER, "open", answer)  # pylint: disable=protected-access
        # Of an OWS ExceptionReport, only its text.
        message = "Input data not valid using mode 1" if body is REFUSED else body.decode()
        with pytest.raises(ToolError, match=f"{code}: {message}"):
            mcp_server._get("http://backend:5000/wps", 1)  # pylint: disable=protected-access


def executes(calls: List[str]) -> List[str]:
    """Keep the Execute requests the adapter sent."""
    return [url for url in calls if dict(parse_qsl(urlsplit(url).query)).get("request") == "Execute"]


def test_run_process_returns_the_catalog_item_inside_the_execute_response(calls: List[str]) -> None:
    """Execute carries the given inputs; the agent gets the output's JSON, not XML."""
    assert mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x", "display": "Raw 1° cells"}) \
        == {"type": "wms", "layers": "sic_forecast_week1_raw"}
    (url,) = executes(calls)
    params = dict(parse_qsl(urlsplit(url).query))
    assert params["identifier"] == "antarctica.sea_ice_forecast"
    assert params["DataInputs"] == "note=x;display=Raw 1° cells"


@pytest.mark.parametrize("identifier", ["unreviewed", "publisher", "antarctica.sea_ice_forecast,publisher"])
def test_processes_not_declared_read_only_are_never_executed(calls: List[str], identifier: str) -> None:
    """No declaration is unreviewed, and any effect beyond read needs a person; a list of processes is not one."""
    with pytest.raises(ToolError):
        mcp_server.run_process(identifier, {"note": "x"})
    assert not executes(calls)


def test_effects_are_listed_with_whether_they_auto_run(calls: List[str]) -> None:
    """describe_process reports what the process declares and the adapter's verdict on it."""
    assert [(described["effects"], described["auto_run"]) for described in map(
        mcp_server.describe_process, ["unreviewed", "publisher", "antarctica.sea_ice_forecast"])] \
        == [([], False), (["publishes", "read"], False), (["read"], True)]
    assert len(calls) == 3


@pytest.mark.parametrize("inputs", [
    {},  # note is required: it has no default
    {"note": "x", "colour": "red"},
    {"note": "x", "week": "9"},
    {"note": "x", "week": "1.0"},
    {"note": "x", "days": "9"},
    {"note": "x", "days": "1.5"},
    {"note": "x", "days": "1..8"},
    {"note": "x", "depth": "3"},
    {"note": "x", "depth": "nan"},
    {"note": "x", "display": "Bicubic"},
    {"note": "x;week=9"},
    {"note": "x@uom=m"},
    {"note": "a=b"},
    {"note": "a&b"},
    {"note": "a\nb"},
    {"note": "a\x00b"},
    {"note": "a%3Bweek%3D9"},  # PyWPS percent-decodes values after splitting them.
    {"note;week": "x"},
])
def test_bad_inputs_are_refused_before_any_execute(calls: List[str], inputs: Dict[str, str]) -> None:
    """Unknown or missing inputs, values DescribeProcess does not allow, and WPS separators never reach Execute."""
    with pytest.raises(ToolError):
        mcp_server.run_process("antarctica.sea_ice_forecast", inputs)
    assert not executes(calls)


def test_values_inside_a_range_and_listed_values_run(calls: List[str]) -> None:
    """A Range is numeric and closed; integers may carry a sign."""
    for inputs in [{"days": "1"}, {"days": "+8"}, {"depth": "0.5"}, {"depth": "2.5"}, {"week": "8"},
                   {"display": "Smoothed"}]:
        mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x", **inputs})
    assert len(executes(calls)) == 6


def test_the_eleventh_execute_in_a_minute_is_refused(calls: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Ten Executes per process per rolling 60 s; the window moves on with the clock."""
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    for _ in range(10):
        mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
        now[0] += 5
    with pytest.raises(ToolError):
        mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
    assert len(executes(calls)) == 10
    now[0] = 1060.5  # The first run is now over a minute old.
    mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
    assert len(executes(calls)) == 11


def test_a_concurrent_burst_sends_exactly_ten_executes(calls: List[str]) -> None:
    """Twenty agents at once still get only ten Executes through."""
    start = threading.Barrier(20)
    refused: List[ToolError] = []

    def run() -> None:
        start.wait()
        try:
            mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
        except ToolError as error:
            refused.append(error)

    threads = [threading.Thread(target=run) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(executes(calls)) == 10 and len(refused) == 10


def test_a_failed_run_reaches_the_agent_as_a_tool_error(calls: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A ProcessFailed answer, though HTTP 200, is the agent's error, with PyWPS's text."""
    fake_get = mcp_server._get  # pylint: disable=protected-access

    def get(url: str, timeout: float) -> bytes:
        return FAILED if "request=Execute" in url else fake_get(url, timeout)

    monkeypatch.setattr(mcp_server, "_get", get)
    with pytest.raises(ToolError, match="Process failed, please check server error log"):
        mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})


def test_an_output_that_is_not_json_is_a_tool_error(calls: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A LiteralData output, or text that is not JSON, reaches the agent as an error it can read."""
    fake_get = mcp_server._get  # pylint: disable=protected-access
    for data in ["<wps:LiteralData>4</wps:LiteralData>", "<wps:ComplexData><![CDATA[not json]]></wps:ComplexData>"]:
        answer = (f'<wps:ExecuteResponse xmlns:wps="http://www.opengis.net/wps/1.0.0" '
                  f'xmlns:ows="http://www.opengis.net/ows/1.1"><wps:ProcessOutputs><wps:Output>'
                  f'<ows:Identifier>out</ows:Identifier><wps:Data>{data}</wps:Data></wps:Output>'
                  f'</wps:ProcessOutputs></wps:ExecuteResponse>').encode("utf-8")

        def get(url: str, timeout: float, body: bytes = answer) -> bytes:
            return body if "request=Execute" in url else fake_get(url, timeout)

        monkeypatch.setattr(mcp_server, "_get", get)
        with pytest.raises(ToolError, match="not JSON"):
            mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})


def test_an_unreachable_backend_is_a_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent learns the backend is down, not just that the tool failed."""
    def refused(url: str, timeout: float) -> None:
        raise URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(mcp_server._OPENER, "open", refused)  # pylint: disable=protected-access
    with pytest.raises(ToolError, match="could not be reached"):
        mcp_server._get("http://backend:5000/wps", 1)  # pylint: disable=protected-access


def test_a_run_timeout_is_a_tool_error_and_runs_stay_on(calls: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that outlasts its 60 s ends the agent's wait; the next run is still sent."""
    fake_get = mcp_server._get  # pylint: disable=protected-access
    timeouts: List[float] = []

    def get(url: str, timeout: float) -> bytes:
        if "request=Execute" in url and not timeouts:
            timeouts.append(timeout)
            raise URLError(TimeoutError("timed out"))
        return fake_get(url, timeout)

    monkeypatch.setattr(mcp_server, "_get", get)
    with pytest.raises(ToolError, match="timed out"):
        mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
    assert timeouts == [60]
    mcp_server.run_process("antarctica.sea_ice_forecast", {"note": "x"})
    assert len(executes(calls)) == 1  # The timed-out Execute was raised before the fake recorded it.


SERVICE = "eddie_antarctica.sea_ice.sea_ice_forecast_process_service"


@pytest.fixture(name="reached")
def real_wps(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Iterator[List[Dict[str, str]]]:
    """Serve the real sea ice forecast process through real PyWPS, as core namespaces it, over a built forecast."""
    forecast = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    # EnvVariable reads every env var as it is imported.
    monkeypatch.setitem(sys.modules, "eddie_antarctica.config", types.SimpleNamespace(EnvVariable=types.SimpleNamespace(
        FORECAST_NETCDF_DIR=tmp_path, FORECAST_NETCDF_LATEST=forecast, EDDIE_PUBLIC_URL="",
        GEOSERVER_HOST="http://localhost", GEOSERVER_PORT="8088", BACKEND_URL=PUBLIC)))
    sys.modules.pop(SERVICE, None)
    process = importlib.import_module(SERVICE).SeaIceForecastProcessService()
    process.identifier = f"antarctica.{process.identifier}"
    config = tmp_path / "pywps.cfg"
    config.write_text(f"[server]\nurl={INTERNAL}/wps\noutputurl={INTERNAL}/outputs/\noutputpath={tmp_path}\n"
                      f"workdir={tmp_path}\n[logging]\nlevel=WARNING\ndatabase=sqlite:///:memory:\n", encoding="utf-8")
    client = Client(pywps.Service(processes=[process], cfgfiles=[str(config)]))
    reached: List[Dict[str, str]] = []

    def open_url(url: str, timeout: float) -> io.BytesIO:  # pylint: disable=unused-argument
        """Answer the adapter's requests to /wps from PyWPS, failing like urllib on anything but 2xx."""
        assert url.startswith(f"{INTERNAL}/wps?")
        query = urlsplit(url).query
        reached.append(dict(parse_qsl(query)))
        response = client.get(f"/?{query}")
        if not 200 <= response.status_code < 300:
            raise HTTPError(url, response.status_code, response.status, {}, io.BytesIO(response.get_data()))
        return io.BytesIO(response.get_data())

    monkeypatch.setattr(mcp_server.EnvVariable, "INTERNAL_BACKEND_URL", INTERNAL)
    monkeypatch.setattr(mcp_server._OPENER, "open", open_url)  # pylint: disable=protected-access
    monkeypatch.setattr(mcp_server, "_runs", {})
    yield reached
    sys.modules.pop(SERVICE, None)


def test_the_sea_ice_forecast_runs_end_to_end(reached: List[Dict[str, str]]) -> None:
    """The real process declares itself read-only, runs with only a week, and hands back that week's layer."""
    (process,) = mcp_server.list_processes()
    assert process["identifier"] == "antarctica.sea_ice_forecast"
    assert process["effects"] == ["read"] and process["auto_run"] is True
    item = mcp_server.run_process("antarctica.sea_ice_forecast", {"week": "1"})
    # display takes its default, the raw cells.
    assert item["type"] == "wms" and item["layers"] == "sic_forecast_week1_raw"
    assert mcp_server.run_process("antarctica.sea_ice_forecast", {"week": "2", "display": "Smoothed"})["layers"] \
        == "sic_forecast_week2"
    assert [query["request"] for query in reached] == ["GetCapabilities"] + ["DescribeProcess", "Execute"] * 2


@pytest.mark.parametrize("week", ["9", "1;display=x"])
def test_the_sea_ice_forecast_refuses_bad_weeks_before_pywps_runs_anything(reached: List[Dict[str, str]],
                                                                           week: str) -> None:
    """Week 9 and a smuggled second input are refused by the adapter; PyWPS only ever describes the process."""
    with pytest.raises(ToolError):
        mcp_server.run_process("antarctica.sea_ice_forecast", {"week": week})
    assert [query["request"] for query in reached] == ["DescribeProcess"]
