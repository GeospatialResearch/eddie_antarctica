# Copyright © 2021-2026 Geospatial Research Institute Toi Hangarau
# LICENSE: https://github.com/GeospatialResearch/Digital-Twins/blob/master/LICENSE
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



"""" Basic UI test on Terria's Frontend"""
import json
import re

import pytest
import pathlib

from eddie.geoserver import Workspaces
from eddie_antarctica.sea_ice import sea_ice_forecast_layer
from eddie_antarctica.sea_ice.inputs import sic_data_from_era5

CATALOG_PATH = pathlib.Path(__file__).resolve().parent.parent /  "terriajs" / "catalog.json"
CONFIG_PATH = pathlib.Path(__file__).resolve().parent.parent / "terriajs" / "client_config.json"


def test_catalog_check_home_coords() -> None:
    """terriajs/catalog.json should be pointing towards the Ross Sea bounding box."""
    # flags changes in the home coordinates

    catalog = json.loads(CATALOG_PATH.read_text())

    assert catalog["homeCamera"] == {
        "west": 151.04,
        "south": -78.60,
        "east": 172.98,
        "north": -76.45
    }

def test_client_config_points_terrain_at_self_hosted_backend() -> None:
    """client_config.json should serve terrain from the backend, not fall back to Cesium Ion (issue #376)."""
    config = json.loads(CONFIG_PATH.read_text())
    assert config["parameters"]["cesiumTerrainUrl"] == "$BACKEND_URL/terrain"


def test_sea_ice_forecast_process_is_listed() -> None:
    """Terria lists the antarctica.sea_ice_forecast WPS process (the core namespaces it), then every run by date."""
    catalog = json.loads(CATALOG_PATH.read_text())
    group = [group for group in catalog["catalog"] if group["name"] == "Sea ice forecast"]

    assert group[0]["members"] == [{
        "type": "wps",
        "name": "Sea ice concentration forecast",
        "description": group[0]["members"][0]["description"],
        "url": "$BACKEND_URL/wps",
        "identifier": "antarctica.sea_ice_forecast",
    }, {
        "type": "terria-reference",
        "name": "Sea ice forecast runs, by date",
        "url": "$BACKEND_URL/sea-ice-forecast-runs.json",
        "isGroup": True,
    }]


def test_sea_ice_input_layers_are_listed() -> None:
    """
    The last group is the core's Input Layers, so Terria merges the two; it holds one layer per ERA5 forecast input.

    The names, workspace and grid are the ones serve_model publishes them under.
    """
    catalog = json.loads(CATALOG_PATH.read_text())
    group = catalog["catalog"][-1]
    assert group["name"] == Workspaces.INPUT_LAYERS_WORKSPACE.replace("_", " ").title()
    sea_ice = [member for member in group["members"] if member["name"] == "Sea ice"]
    week = [member for member in sea_ice[0]["members"] if member["name"] == "Input layers for this week"]
    layers = week[0]["members"]

    assert [item["layers"] for item in layers] == [
        f"era5_{short}" for short in sic_data_from_era5.ERA5_CDS_RENAME if short != "lsm"]
    assert {item["crs"] for item in layers} == {"EPSG:4326"}
    assert {item["url"] for item in layers} == {"$GEOSERVER_URL/geoserver/sea_ice_inputs/wms"}


def test_every_catalog_style_has_an_sld() -> None:
    """GeoServer names each style after its .sld file (eddie add_style), so a catalog style with no such file renders nothing."""
    styles = set(re.findall(r'\\?"styles\\?": *\\?"([^"\\]+)', CATALOG_PATH.read_text()))
    sld_names = {sld.stem for sld in (CATALOG_PATH.parent.parent / "src" / "static" / "geo").glob("*.sld")}

    assert styles - sld_names == set()


def test_every_backend_link_in_the_catalog_is_a_served_route() -> None:
    """A catalog item pointing at a retired route charts nothing, with no error; read the routes from the source."""
    src = CATALOG_PATH.parent.parent / "src" / "eddie_antarctica"
    routes = set(re.findall(r"""\.route\(['"]([^'"]+)['"]""", (src / "blueprint.py").read_text()))
    routes |= {"/", "/health-check", "/terria-catalog.json", "/wps"}  # served by the core app (eddie.app)
    routes.add(re.search(r'TIMESERIES_ROUTE = "([^"]+)"', (src / "sea_ice" / "sea_ice_forecast_layer.py").read_text())[1])
    patterns = [re.compile(re.sub(r"<(?:path:)?\w+>", lambda m: ".+" if "path:" in m[0] else "[^/]+", route) + "$")
                for route in routes]
    links = set(re.findall(r"\$BACKEND_URL(/[^\"\\?]*)", CATALOG_PATH.read_text()))
    # A cesium-terrain url is a tileset base; Cesium requests <url>/layer.json, so check that instead.
    terrain_bases = set(re.findall(r'"type": "cesium-terrain".*?"url": "\$BACKEND_URL(/[^"]*)"',
                                   CATALOG_PATH.read_text(), re.DOTALL))
    links = {f"{link}/layer.json" if link in terrain_bases else link for link in links}

    assert {link for link in links if not any(p.match(link) for p in patterns)} == set()



def test_every_catalog_wms_layer_is_requested_in_4326() -> None:
    """Web Mercator stops at 85.05°S; every WMS layer asks GeoServer for EPSG:4326, which reaches the pole."""
    catalog = json.loads(CATALOG_PATH.read_text())
    wms = [item for group in catalog["catalog"] for item in group.get("members", []) if item.get("type") == "wms"]
    assert wms and [item["name"] for item in wms if item.get("crs") != "EPSG:4326"] == []

