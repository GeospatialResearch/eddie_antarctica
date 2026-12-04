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
The Terria folder for the ERA5 forecast inputs ``serve_model`` publishes each Monday, named with their week's last day.

Kept free of the model, Celery and env vars, so the web app can serve it and it tests alone.
"""
import datetime
import pathlib
from typing import Any, Dict

# Not the core's input_layers, which the core lists flat in Terria; the catalog lists these under Input Layers.
INPUTS_WORKSPACE = "sea_ice_inputs"

# Short ERA5 name: (Terria name, style, description), in the order sic_data_from_era5 fetches them, land mask left out.
ERA5_ITEMS = {
    "u10": ("10 m wind, eastward component", "era5_wind_component",
            "Weekly mean eastward (u) wind 10 m above the surface, in metres per second. Positive blows towards the "
            "east."),
    "v10": ("10 m wind, northward component", "era5_wind_component",
            "Weekly mean northward (v) wind 10 m above the surface, in metres per second. Positive blows towards the "
            "north."),
    "t2m": ("2 m air temperature", "era5_t2m",
            "Weekly mean air temperature 2 m above the surface. The legend is in degrees Celsius, from -70 ℃ to 20 ℃."),
    "msl": ("Mean sea level pressure", "era5_msl",
            "Weekly mean pressure at sea level. The legend is in hectopascals, from 940 hPa to 1040 hPa."),
    "tp": ("Total precipitation", "era5_tp",
           "Rain and snow per day, averaged over the week, as millimetres of water. Cells under 0.1 mm are left "
           "clear."),
    "sst": ("Sea surface temperature", "era5_sst",
            "Weekly mean sea surface temperature. The legend is in degrees Celsius, from -2 ℃ to 20 ℃. Land is left "
            "clear."),
}


def inputs_catalog(inputs_dir: pathlib.Path, geoserver_url: str) -> Dict[str, Any]:
    """
    Build the Terria init file holding this week's ERA5 input layers, in one folder named with their week's last day.

    Parameters
    ----------
    inputs_dir : pathlib.Path
        Where the weekly inputs task writes its ``sic_inputs_<last day>/`` folders.
    geoserver_url : str
        Public GeoServer root, e.g. ``http://localhost:8088``.

    Returns
    -------
    Dict[str, Any]
        ``{"catalog": [one group]}``, the group named "Input layers for this week (dd/mm/yy)" after the newest inputs
        folder's last day, the end of the week the layers show, or with no date before the first inputs are fetched.
    """
    # ponytail: assumes the newest inputs folder is the one the published run used; a forecast that failed after its
    # inputs were fetched leaves last week's layers under this week's date until the next run.
    folders = sorted(inputs_dir.glob("sic_inputs_????-??-??"))
    day = datetime.date.fromisoformat(folders[-1].name.removeprefix("sic_inputs_")) if folders else None
    return {"catalog": [{
        "type": "group",
        "name": f"Input layers for this week ({day:%d/%m/%y})" if day else "Input layers for this week",
        "description": "The ECMWF ERA5 weather fields the newest sea ice forecast was run on, on the model's 1-degree "
                       "grid, averaged over the last week of input data as the model sees it: the week before the "
                       "forecast's week 1 begins. Replaced every Monday with the new forecast.",
        "members": [{
            "type": "wms",
            "name": name,
            "description": description,
            "url": f"{geoserver_url}/geoserver/{INPUTS_WORKSPACE}/wms",
            "layers": f"era5_{short}",
            "styles": style,
            "crs": "EPSG:4326",
        } for short, (name, style, description) in ERA5_ITEMS.items()],
    }]}
