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


"""
A dev-only MCP adapter, so any MCP client can use the twin's existing catalog, point-query and WPS APIs.

It imports no plugin code: it reads the same init files Terria loads and calls the backend over HTTP. The agent
names a catalog item and a point, never a URL; the adapter checks the item's click URL against an allowlist and
builds the request itself. It runs a WPS process only when the process declares that it only reads: each process
lists its effects as ``ows:Metadata`` with role ``urn:eddie:agent-effects``. Run it with
``python -m eddie_antarctica.mcp_server``. The port is unauthenticated, so it is for trusted local users only.
"""
import collections
import json
import logging
import math
import re
import threading
import time
import urllib.request
from typing import Deque, Dict, Iterable, List, Optional, Set
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from eddie.config import EnvVariable as EnvVarBase

log = logging.getLogger(__name__)


class EnvVariable(EnvVarBase):  # pylint: disable=too-few-public-methods
    """The adapter's settings, on top of the core's."""

    # The backend as the adapter reaches it on the compose network.
    INTERNAL_BACKEND_URL = EnvVarBase._get_env_variable("EDDIE_INTERNAL_BACKEND_URL", default="http://backend:5000")
    # Terria's own init file ("catalog" in terriajs/client_config.json), as Terria serves it.
    CATALOG_URL = EnvVarBase._get_env_variable("EDDIE_MCP_CATALOG_URL",
                                               default="http://terria_map:3001/init/catalog.json")
    # The value terriajs/entrypoint.sh substitutes for $BACKEND_URL; click URLs must start with it.
    PUBLIC_BACKEND_URL = EnvVarBase._get_env_variable("EDDIE_MCP_PUBLIC_BACKEND_URL", default="http://localhost:5000")
    # Click routes an agent may query, each proven against Terria's own request first.
    QUERY_ROUTES = set(EnvVarBase._get_env_variable(
        "EDDIE_MCP_QUERY_ROUTES", default="/sea-ice-forecast-timeseries").replace(",", " ").split())
    PORT = int(EnvVarBase._get_env_variable("EDDIE_MCP_PORT", default="8765"))


# The only item-supplied click parameters the supported route reads, with the values it accepts.
ALLOWED_CLICK_PARAMETERS = {"interpolations": {"nearest neighbor", "bilinear"}, "timeline": {"true", "false"}}
QUERY_TIMEOUT_SECONDS = 30
RUN_TIMEOUT_SECONDS = 60
# At most this many Execute attempts per process in any rolling RUN_WINDOW_SECONDS.
RUNS_PER_WINDOW = 10
RUN_WINDOW_SECONDS = 60
# The xlink:role of the ows:Metadata entries in which a process declares its effects, one entry per effect.
EFFECTS_ROLE = "urn:eddie:agent-effects"
# The only effects a process may declare and still be run without a person: "read" changes nothing, it only reads
# published data. Any other effect (publishes, network, compute) needs a person, and no declaration means unreviewed.
AUTO_RUN_EFFECTS = {"read"}
# Characters that split WPS KVP DataInputs into inputs (;), a value from its name (=), attributes (@), or the query (&),
# and % because PyWPS percent-decodes each value after splitting, so %3B would arrive as a ;.
WPS_SEPARATORS = set(";=@&%")
OWS = "{http://www.opengis.net/ows/1.1}"
WPS = "{http://www.opengis.net/wps/1.0.0}"
XLINK = "{http://www.w3.org/1999/xlink}"
# Half the side of the GetFeatureInfo box drawn around a point, in degrees: its one pixel is centred on the point.
HALF_BOX = 0.0005

CATALOG: Dict[str, dict] = {}
_query_lock = threading.Lock()
# ponytail: in-memory flag for one dev process; a restart is the operator's "backend work has drained".
_queries_disabled = threading.Event()
# Start times of each process's recent Execute attempts, oldest first.
_runs: Dict[str, Deque[float]] = {}
_runs_lock = threading.Lock()

mcp = MCPServer("eddie", instructions="Read the digital twin's catalog, query a point on a layer, and look up and "
                                      "run its read-only WPS processes. Call list_catalog first to find item IDs.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn every redirect into an error, so a backend can never send the adapter elsewhere."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:  # pylint: disable=unused-argument
        """
        Refuse to follow the redirect: returning None makes urllib raise it as an HTTPError.

        Parameters
        ----------
        *args : object
            Ignored.
        **kwargs : object
            Ignored.
        """


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(url: str, timeout: float) -> bytes:
    """
    Fetch a URL with redirects off.

    Parameters
    ----------
    url : str
        The URL to GET.
    timeout : float
        Seconds to wait for the connection and for each read.

    Returns
    -------
    bytes
        The response body.

    Raises
    ------
    ToolError
        If the backend answers with an error or a redirect, carrying the text of its OWS exception, or else the start
        of its answer, for the agent; or if it cannot be reached.
    """
    try:
        with _OPENER.open(url, timeout=timeout) as response:
            return response.read()
    except HTTPError as error:
        body = error.read()
        try:
            message = "; ".join(_exception_texts(ElementTree.fromstring(body)))
        except ElementTree.ParseError:
            message = ""
        raise ToolError(f"The backend answered {error.code}: {message or body[:500].decode('utf-8', 'replace')}") \
            from error
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise  # The caller decides what a timeout means.
        raise ToolError(f"The backend could not be reached: {error.reason}") from error


def _exception_texts(answer: ElementTree.Element) -> List[str]:
    """
    Read the texts of the OWS exceptions in a WPS answer: an ExceptionReport, or a run's ProcessFailed.

    Parameters
    ----------
    answer : ElementTree.Element
        A parsed WPS answer.

    Returns
    -------
    List[str]
        One text per exception; empty if the answer reports none.
    """
    return [exception.findtext(f"{OWS}ExceptionText", "").strip() for exception in answer.iter(f"{OWS}Exception")]


def _items(members: Iterable[dict], path: str = "") -> Iterable[tuple]:
    """
    Walk a Terria catalog, yielding each non-group item with its ID, the group path plus its name.

    Parameters
    ----------
    members : Iterable[dict]
        Catalog members, groups or items.
    path : str
        The group path above these members.

    Yields
    ------
    tuple
        (item ID, item).
    """
    for member in members:
        item_id = f"{path}{member.get('name', '')}"
        if member.get("type") == "group":
            yield from _items(member.get("members", []), f"{item_id}/")
        else:
            yield item_id, member


def load_catalog() -> Dict[str, dict]:
    """
    Fetch both of Terria's init files and index their items by ID.

    Returns
    -------
    Dict[str, dict]
        Catalog item by ID.

    Raises
    ------
    ValueError
        If two items share an ID, as an agent could not say which one it means.
    """
    catalog: Dict[str, dict] = {}
    for url in [EnvVariable.CATALOG_URL, f"{EnvVariable.INTERNAL_BACKEND_URL}/terria-catalog.json"]:
        for item_id, item in _items(json.loads(_get(url, QUERY_TIMEOUT_SECONDS))["catalog"]):
            if item_id in catalog:
                raise ValueError(f"Two catalog items share the ID {item_id!r}")
            catalog[item_id] = item
    return catalog


def approved_route(click_url: str, public_backend_url: str, routes: Set[str]) -> str:
    """
    Check a catalog click URL points at an allowlisted route of the public backend, and return that route.

    Parameters
    ----------
    click_url : str
        The item's ``getFeatureInfoUrl`` as Terria received it.
    public_backend_url : str
        The backend root Terria was given, possibly with a path such as ``/api``.
    routes : Set[str]
        Exact routes that may be queried.

    Returns
    -------
    str
        The route, e.g. ``/sea-ice-forecast-timeseries``.

    Raises
    ------
    ValueError
        If the URL has credentials, a query, a fragment or an escaped character, another origin, or a path that is
        not the public base path followed by an allowlisted route.
    """
    # Checked on the raw string: urlsplit drops tabs and newlines and accepts empty credentials, queries and fragments.
    if any(char in click_url for char in "@?#%\\") or not click_url.isprintable() or " " in click_url:
        raise ValueError("click URL has credentials, a query, a fragment, or an escaped or unprintable character")
    url, base = urlsplit(click_url), urlsplit(public_backend_url)
    # Exact text, so another spelling of the same host or port (LOCALHOST, :05000) is refused too.
    if (url.scheme, url.netloc) != (base.scheme, base.netloc):
        raise ValueError("click URL is not on the public backend")
    prefix = base.path.rstrip("/")
    route = url.path[len(prefix):]
    if not url.path.startswith(prefix) or route not in routes:
        raise ValueError(f"click route {url.path!r} is not allowlisted")
    return route


def why_not_queryable(item: dict, public_backend_url: str, routes: Set[str]) -> Optional[str]:
    """
    Say why a catalog item cannot be point-queried, or None if it can.

    Parameters
    ----------
    item : dict
        The Terria catalog item.
    public_backend_url : str
        The backend root Terria was given.
    routes : Set[str]
        Exact routes that may be queried.

    Returns
    -------
    Optional[str]
        The reason, or None when the item is queryable.
    """
    if item.get("type") != "wms" or not isinstance(item.get("getFeatureInfoUrl"), str):
        return "not a WMS layer with a click URL"
    click_format = item.get("getFeatureInfoFormat")
    if not isinstance(click_format, dict) or click_format.get("format") != "text/csv":
        return "its click does not return CSV"
    try:
        approved_route(item["getFeatureInfoUrl"], public_backend_url, routes)
    except ValueError as error:
        return str(error)
    params = item.get("getFeatureInfoParameters", {})
    if not isinstance(params, dict):
        return "its click parameters are not an object"
    for key, value in params.items():
        if not isinstance(value, str) or value not in ALLOWED_CLICK_PARAMETERS.get(key, ()):
            return f"click parameter {key}={value!r} is not allowlisted"
    return None


@mcp.tool()
def list_catalog() -> List[dict]:
    """
    List every catalog layer by ID, marking whether query_point can query it and, if not, why.

    Returns
    -------
    List[dict]
        One entry per layer: id, type, queryable and reason.
    """
    log.info("list_catalog")
    return [{"id": item_id, "type": item.get("type"), "queryable": reason is None, "reason": reason}
            for item_id, item in CATALOG.items()
            for reason in [why_not_queryable(item, EnvVariable.PUBLIC_BACKEND_URL, EnvVariable.QUERY_ROUTES)]]


@mcp.tool()
def query_point(item_id: str, lon: float, lat: float) -> str:  # pylint: disable=missing-raises-doc
    """
    Get what Terria shows when a person clicks a layer at a point: for the sea ice forecast timeline, a CSV chart.

    Parameters
    ----------
    item_id : str
        A queryable ID from list_catalog.
    lon : float
        Longitude in degrees; wrapped into -180..180.
    lat : float
        Latitude in degrees, -90..90.

    Returns
    -------
    str
        The CSV the backend returns.

    Raises
    ------
    ToolError
        If the item is unknown or not queryable, the latitude is out of range, another query is running, the
        backend times out or cannot be reached, or an earlier timeout turned point queries off.
    """
    log.info("query_point item_id=%r lon=%r lat=%r", item_id, lon, lat)
    if item_id not in CATALOG:
        raise ToolError(f"Unknown catalog item {item_id!r}; call list_catalog")
    item = CATALOG[item_id]
    reason = why_not_queryable(item, EnvVariable.PUBLIC_BACKEND_URL, EnvVariable.QUERY_ROUTES)
    if reason:
        raise ToolError(f"{item_id!r} is not queryable: {reason}")
    if not (math.isfinite(lon) and -90 <= lat <= 90):
        raise ToolError("lon must be a finite number and lat within -90..90")
    lon = (lon + 180) % 360 - 180
    route = approved_route(item["getFeatureInfoUrl"], EnvVariable.PUBLIC_BACKEND_URL, EnvVariable.QUERY_ROUTES)
    params = {**item.get("getFeatureInfoParameters", {}),
              "service": "WMS", "version": "1.3.0", "request": "GetFeatureInfo", "crs": "EPSG:4326",
              # WMS 1.3.0 with EPSG:4326 orders the box lat,lon.
              "bbox": f"{lat - HALF_BOX},{lon - HALF_BOX},{lat + HALF_BOX},{lon + HALF_BOX}",
              "width": "1", "height": "1", "i": "0", "j": "0", "info_format": "text/csv"}
    url = f"{EnvVariable.INTERNAL_BACKEND_URL}{route}?{urlencode(params)}"
    if _queries_disabled.is_set():
        raise ToolError("Point queries are off after a timeout; restart the adapter once the backend is idle")
    if not _query_lock.acquire(blocking=False):  # pylint: disable=consider-using-with
        raise ToolError("busy: another point query is running")
    try:
        return _get(url, QUERY_TIMEOUT_SECONDS).decode("utf-8")
    except (TimeoutError, URLError) as error:  # A read times out bare; a connect timeout comes wrapped.
        if not isinstance(getattr(error, "reason", error), TimeoutError):
            raise
        _queries_disabled.set()
        log.warning("query_point timed out; point queries are off until restart")
        raise ToolError("The chart timed out; point queries are now off until the adapter is restarted") from error
    finally:
        _query_lock.release()


def _wps(request: str, timeout: float = QUERY_TIMEOUT_SECONDS, **params: str) -> ElementTree.Element:
    """
    Send a WPS 1.0.0 KVP request to the backend and parse its XML.

    Parameters
    ----------
    request : str
        GetCapabilities, DescribeProcess or Execute.
    timeout : float
        Seconds to wait for the connection and for each read.
    **params : str
        Extra query parameters.

    Returns
    -------
    ElementTree.Element
        The parsed answer.
    """
    query = urlencode({"service": "WPS", "version": "1.0.0", "request": request, **params})
    try:
        return ElementTree.fromstring(_get(f"{EnvVariable.INTERNAL_BACKEND_URL}/wps?{query}", timeout))
    except ElementTree.ParseError as error:
        raise ToolError(f"The backend's WPS answer is not XML: {error}") from error


def _effects(process: ElementTree.Element) -> List[str]:
    """
    Read the effects a process declares, from GetCapabilities or DescribeProcess.

    Parameters
    ----------
    process : ElementTree.Element
        A wps:Process or ProcessDescription.

    Returns
    -------
    List[str]
        Its declared effects, sorted; empty if it declares none.
    """
    return sorted({metadata.get(f"{XLINK}title", "") for metadata in process.findall(f"{OWS}Metadata")
                   if metadata.get(f"{XLINK}role") == EFFECTS_ROLE})


def why_not_auto_run(effects: Iterable[str]) -> Optional[str]:
    """
    Say why a process with these declared effects may not run without a person, or None if it may.

    Parameters
    ----------
    effects : Iterable[str]
        The effects the process declares.

    Returns
    -------
    Optional[str]
        The reason, or None when the process declares exactly AUTO_RUN_EFFECTS.
    """
    effects = set(effects)
    if not effects:
        return "it declares no effects, so nobody has reviewed what it does"
    if effects != AUTO_RUN_EFFECTS:
        return f"it declares effects that need a person: {', '.join(sorted(effects - AUTO_RUN_EFFECTS))}"
    return None


def _allows(allowed: str, value: str) -> bool:
    """
    Check a value against one of describe_process's allowed values.

    Parameters
    ----------
    allowed : str
        A listed value, or a closed numeric Range as "min..max".
    value : str
        The agent's value.

    Returns
    -------
    bool
        True if the value is the listed value, or a number within the range.
    """
    low, separator, high = allowed.partition("..")
    try:
        bounds = (float(low), float(high)) if separator else None
    except ValueError:
        bounds = None
    if bounds is None:
        return value == allowed
    try:
        return bounds[0] <= float(value) <= bounds[1]
    except ValueError:
        return False


def why_bad_inputs(described: List[dict], inputs: Dict[str, str]) -> Optional[str]:
    """
    Say why inputs do not fit a process's description, or None if they do.

    Parameters
    ----------
    described : List[dict]
        The process's inputs, as describe_process reports them.
    inputs : Dict[str, str]
        The agent's input values by identifier.

    Returns
    -------
    Optional[str]
        The reason, or None when every input is known and allowed, and every required one is given.
    """
    by_id = {described_input["identifier"]: described_input for described_input in described}
    for name, value in inputs.items():
        if WPS_SEPARATORS & set(name + value) or not (name + value).isprintable():
            return f"input {name!r} has one of {''.join(sorted(WPS_SEPARATORS))} or a control character"
        if name not in by_id:
            return f"unknown input {name!r}"
        if by_id[name]["data_type"] == "integer" and not re.fullmatch(r"[+-]?[0-9]+", value):
            return f"input {name!r} must be an integer"
        allowed = by_id[name]["allowed_values"]
        if allowed is not None and not any(_allows(option, value) for option in allowed):
            return f"input {name!r} must be one of {allowed}"
    missing = [name for name, described_input in by_id.items() if described_input["required"] and name not in inputs]
    return f"missing required inputs {missing}" if missing else None


def _start_run(identifier: str) -> None:
    """
    Record an Execute attempt for a process, unless it has had RUNS_PER_WINDOW in the last RUN_WINDOW_SECONDS.

    Parameters
    ----------
    identifier : str
        The process identifier.

    Raises
    ------
    ToolError
        If the process has reached its limit; nothing is recorded then.
    """
    with _runs_lock:
        now = time.monotonic()
        started = _runs.setdefault(identifier, collections.deque())
        while started and started[0] <= now - RUN_WINDOW_SECONDS:
            started.popleft()
        if len(started) >= RUNS_PER_WINDOW:
            raise ToolError(f"{identifier!r} has run {RUNS_PER_WINDOW} times in the last {RUN_WINDOW_SECONDS} s; "
                            "wait and try again")
        started.append(now)


@mcp.tool()
def list_processes() -> List[dict]:
    """
    List the twin's WPS processes.

    Returns
    -------
    List[dict]
        One entry per process: identifier, title, abstract, its declared effects, and whether run_process may run it.
    """
    log.info("list_processes")
    return [{"identifier": process.findtext(f"{OWS}Identifier"), "title": process.findtext(f"{OWS}Title"),
             "abstract": process.findtext(f"{OWS}Abstract"), "effects": effects,
             "auto_run": why_not_auto_run(effects) is None}
            for process in _wps("GetCapabilities").iter(f"{WPS}Process") for effects in [_effects(process)]]


@mcp.tool()
def describe_process(identifier: str) -> dict:
    """
    Describe a WPS process's inputs: their types, allowed values and defaults, and which are required.

    Parameters
    ----------
    identifier : str
        A process identifier from list_processes.

    Returns
    -------
    dict
        identifier, title, abstract, effects, auto_run and inputs.
    """
    log.info("describe_process identifier=%r", identifier)
    process = _wps("DescribeProcess", identifier=identifier).find("ProcessDescription")
    inputs = []
    for wps_input in process.iter("Input"):
        allowed = wps_input.find(f".//{OWS}AllowedValues")
        default = wps_input.findtext(".//DefaultValue")
        inputs.append({
            "identifier": wps_input.findtext(f"{OWS}Identifier"),
            "title": wps_input.findtext(f"{OWS}Title"),
            "data_type": wps_input.findtext(f".//{OWS}DataType"),
            # A Range is reported as "min..max".
            "allowed_values": None if allowed is None else [
                value.text if value.tag == f"{OWS}Value"
                else f"{value.findtext(f'{OWS}MinimumValue')}..{value.findtext(f'{OWS}MaximumValue')}"
                for value in allowed],
            "default": default,
            # PyWPS reports minOccurs="1" for an input it fills from DefaultValue.
            "required": int(wps_input.get("minOccurs", "1")) > 0 and default is None,
        })
    effects = _effects(process)
    return {"identifier": process.findtext(f"{OWS}Identifier"), "title": process.findtext(f"{OWS}Title"),
            "abstract": process.findtext(f"{OWS}Abstract"), "effects": effects,
            "auto_run": why_not_auto_run(effects) is None, "inputs": inputs}


@mcp.tool()
def run_process(identifier: str, inputs: Dict[str, str]) -> dict:  # pylint: disable=missing-raises-doc
    """
    Run a WPS process that declares it only reads, and return its output: for the sea ice forecast, a Terria item.

    Parameters
    ----------
    identifier : str
        A process identifier from list_processes whose auto_run is true.
    inputs : Dict[str, str]
        Input values by identifier, as describe_process lists them; inputs with a default may be left out.

    Returns
    -------
    dict
        The output's JSON; with several outputs, each output's JSON by its identifier.

    Raises
    ------
    ToolError
        If the process is not declared read-only, an input is unknown, missing or not allowed, the process has run
        too often in the last minute, the run fails or times out, or the backend cannot be reached. Nothing is
        executed for the first three.
    """
    log.info("run_process identifier=%r inputs=%r", identifier, inputs)
    described = describe_process(identifier)
    # DescribeProcess answers a list of identifiers, or "all", with every process they name.
    reason = (f"{identifier!r} is not one process" if described["identifier"] != identifier else None) \
        or why_not_auto_run(described["effects"]) or why_bad_inputs(described["inputs"], inputs)
    if reason:
        raise ToolError(f"{identifier!r} was not run: {reason}")
    _start_run(identifier)
    try:
        answer = _wps("Execute", RUN_TIMEOUT_SECONDS, identifier=identifier,
                      DataInputs=";".join(f"{name}={value}" for name, value in inputs.items()))
    except (TimeoutError, URLError) as error:  # A read times out bare; a connect timeout comes wrapped.
        if not isinstance(getattr(error, "reason", error), TimeoutError):
            raise
        raise ToolError(f"The run timed out after {RUN_TIMEOUT_SECONDS} s; it may still finish on the backend") \
            from error
    errors = _exception_texts(answer)
    if errors or answer.find(f".//{WPS}ProcessFailed") is not None:
        raise ToolError(f"{identifier!r} failed: {'; '.join(errors)}")
    try:
        outputs = {output.findtext(f"{OWS}Identifier"): json.loads(output.findtext(f".//{WPS}ComplexData") or "")
                   for output in answer.iter(f"{WPS}Output")}
    except ValueError as error:
        raise ToolError(f"{identifier!r} ran, but an output is not JSON data: {error}") from error
    return outputs.popitem()[1] if len(outputs) == 1 else outputs


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    CATALOG.update(load_catalog())
    mcp.run("streamable-http", host="0.0.0.0", port=EnvVariable.PORT, stateless_http=True, json_response=True,
            # Binding 0.0.0.0 turns off the SDK's localhost protection, so name the exact hosts and allow no
            # browser origin at all: other localhost ports (Terria, GeoServer) are foreign too.
            transport_security=TransportSecuritySettings(
                allowed_hosts=[f"127.0.0.1:{EnvVariable.PORT}", f"localhost:{EnvVariable.PORT}"], allowed_origins=[]))
