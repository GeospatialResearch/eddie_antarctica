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


"""Tests for the MCP adapter: catalog checks, the point query it builds, and WPS parsing. No network."""
import io
import json
import pathlib
import threading
from typing import Dict, List
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from eddie_antarctica import mcp_server, wms_point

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
    xmlns:ows="http://www.opengis.net/ows/1.1">
  <wps:ProcessOfferings><wps:Process wps:processVersion="None">
    <ows:Identifier>antarctica.sea_ice_forecast</ows:Identifier>
    <ows:Title>Sea ice concentration forecast</ows:Title>
    <ows:Abstract>Map one week of the 8-week sea ice concentration forecast.</ows:Abstract>
  </wps:Process></wps:ProcessOfferings></wps:Capabilities>"""
DESCRIPTION = """<wps:ProcessDescriptions xmlns:wps="http://www.opengis.net/wps/1.0.0"
    xmlns:ows="http://www.opengis.net/ows/1.1"><ProcessDescription>
  <ows:Identifier>antarctica.sea_ice_forecast</ows:Identifier><ows:Title>Sea ice concentration forecast</ows:Title>
  <ows:Abstract>Map one week.</ows:Abstract>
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
  </DataInputs></ProcessDescription></wps:ProcessDescriptions>""".encode("utf-8")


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
            return DESCRIPTION
        return b"date,value\n2026-12-01,0.5\n"

    monkeypatch.setattr(mcp_server.EnvVariable, "PUBLIC_BACKEND_URL", PUBLIC)
    monkeypatch.setattr(mcp_server.EnvVariable, "INTERNAL_BACKEND_URL", INTERNAL)
    monkeypatch.setattr(mcp_server.EnvVariable, "CATALOG_URL", CATALOG_URL)
    monkeypatch.setattr(mcp_server.EnvVariable, "QUERY_ROUTES", {"/sea-ice-forecast-timeseries"})
    monkeypatch.setattr(mcp_server, "_get", get)
    monkeypatch.setattr(mcp_server, "_queries_disabled", threading.Event())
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
        "abstract": "Map one week of the 8-week sea ice concentration forecast."}]
    assert calls == [f"{INTERNAL}/wps?service=WPS&version=1.0.0&request=GetCapabilities"]


def test_describe_process_treats_inputs_with_defaults_as_optional(calls: List[str]) -> None:
    """Inputs PyWPS fills from a DefaultValue are optional, though it reports minOccurs=1."""
    described = mcp_server.describe_process("antarctica.sea_ice_forecast")
    week, display, note, days = described["inputs"]
    assert days["allowed_values"] == ["1..8"] and days["required"] is False
    assert week == {"identifier": "week", "title": "Forecast week (1-8)", "data_type": "integer",
                    "allowed_values": ["1", "8"], "default": "8", "required": False}
    assert display["allowed_values"] == ["Raw 1° cells", "Smoothed"] and display["required"] is False
    assert note["required"] is True and note["allowed_values"] is None and note["default"] is None
    (url,) = calls
    assert dict(parse_qsl(urlsplit(url).query))["identifier"] == "antarctica.sea_ice_forecast"


def test_backend_errors_and_redirects_reach_the_agent_as_tool_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 400 carries the backend's own message; a redirect is never followed."""
    for code, body in [(400, b"Unknown process nope"), (302, b"")]:
        def answer(url: str, timeout: float, status: int = code, text: bytes = body) -> None:
            raise HTTPError(url, status, "", {}, io.BytesIO(text))

        monkeypatch.setattr(mcp_server._OPENER, "open", answer)  # pylint: disable=protected-access
        with pytest.raises(ToolError, match=f"{code}: {body.decode()}"):
            mcp_server._get("http://backend:5000/wps", 1)  # pylint: disable=protected-access
