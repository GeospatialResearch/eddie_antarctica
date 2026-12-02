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
"""Tests for the sea ice forecast WPS process's catalog member and the forecast runs catalog."""
import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest
import xarray as xr

from eddie_antarctica.sea_ice import sea_ice_forecast_layer
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod


def test_catalog_item_is_a_charted_wms_layer_for_the_week() -> None:
    """Terria gets a ready WMS layer, named for its week and date, that charts from the backend."""
    item = json.loads(sea_ice_forecast_layer.catalog_item(3, "2026-10-08", "http://gs:8088", "http://be:5000"))

    assert item == {
        "type": "wms",
        "name": "Sea ice concentration -- week 3 (2026-10-08)",
        "url": "http://gs:8088/geoserver/static_files/wms",
        "layers": "sic_forecast_week3_raw",
        "styles": "sic_forecast_8w",
        "crs": "EPSG:4326",
        "supportsGetTimeseries": True,
        "getFeatureInfoUrl": "http://be:5000/sea-ice-forecast-timeseries",
        "getFeatureInfoParameters": {"interpolations": "nearest neighbor"},
    }


def test_the_layer_draws_and_charts_the_display_chosen_in_the_form() -> None:
    """Each form label maps to the GeoServer interpolation the layer draws with, which its clicks send to the chart."""
    for label, interpolation in sea_ice_forecast_layer.DISPLAY_LABELS.items():
        item = json.loads(sea_ice_forecast_layer.catalog_item(3, "2026-10-08", "http://gs:8088", "http://be:5000",
                                                              interpolation))
        assert item["getFeatureInfoParameters"] == {"interpolations": interpolation}, label
        assert "parameters" not in item, label
        assert interpolation in sea_ice_forecast_layer.CHART_METHODS, label
        assert item["layers"] == {"Raw 1° cells": "sic_forecast_week3_raw", "Smoothed": "sic_forecast_week3"}[label]
    assert list(sea_ice_forecast_layer.DISPLAY_LABELS) == ["Raw 1° cells", "Smoothed"]


@pytest.mark.parametrize("interpolation, method", [("nearest neighbor", ChartMethod.NEAREST),
                                                   ("bilinear", ChartMethod.LINEAR),
                                                   (None, ChartMethod.NEAREST), ("", ChartMethod.NEAREST)])
def test_chart_method_follows_the_display_mode(interpolation: str, method: ChartMethod) -> None:
    """The chart follows the map; a click with no mode is drawn by GeoServer's default, nearest neighbour."""
    assert sea_ice_forecast_layer.CHART_METHODS[interpolation or "nearest neighbor"] is method


@pytest.mark.parametrize("interpolation", ["bicubic", "nearest", "junk"])
def test_chart_method_rejects_values_with_no_chart_mode(interpolation: str) -> None:
    """Reject GeoServer's bicubic or a misspelt mode (the route's 400), rather than chart it as something else."""
    with pytest.raises(KeyError):
        sea_ice_forecast_layer.CHART_METHODS[interpolation]  # noqa: B018


def test_week_date_is_read_from_the_forecast(tmp_path: Path) -> None:
    """Run Analysis titles the week's layer with that week's date from the newest forecast, without drawing it."""
    path = tmp_path / "sic_forecast_8w_2026-10-26.nc"
    xr.Dataset(coords={"time": pd.date_range("2026-10-26", periods=8, freq="7D")}).to_netcdf(path)

    assert sea_ice_forecast_layer.week_date(path, 1) == "2026-10-26"
    assert sea_ice_forecast_layer.week_date(path, 8) == "2026-12-14"


def test_a_runs_layers_are_named_for_its_week_1_date() -> None:
    """A run's layers keep their names however many runs follow it."""
    assert sea_ice_forecast_layer.run_layer_name(3, "2026-11-24") == "sic_forecast_week3_2026-11-24"


def run_group(week1: str, dates: List[str]) -> Dict[str, Any]:
    """
    Spell out one run's expected group.

    Parameters
    ----------
    week1 : str
        The run's week 1 date, ``YYYY-MM-DD``, as its layers are named.
    dates : List[str]
        Each week's date, ``DD/MM/YY``.

    Returns
    -------
    Dict[str, Any]
        The Terria group.
    """
    return {"type": "group", "name": f"Forecast from {dates[0]}", "members": [{
        "type": "wms",
        "name": f"Week {week} ({date})",
        "url": "http://gs:8088/geoserver/static_files/wms",
        "layers": f"sic_forecast_week{week}_{week1}",
        "styles": "sic_forecast_8w_percent",
        "crs": "EPSG:4326",
    } for week, date in enumerate(dates, start=1)]}


def test_runs_catalog_lists_every_published_run_newest_first_each_by_its_own_dates(tmp_path: Path) -> None:
    """Each run is headed by its week 1 date and numbers its own weeks; a skipped week leaves a gap; nothing charts."""
    for week1 in ("2026-11-03", "2026-11-17", "2026-11-24"):
        (tmp_path / f"sic_forecast_8w_{week1}.nc").touch()
    published = [f"sic_forecast_week8_{week1}" for week1 in ("2026-11-03", "2026-11-17", "2026-11-24")]

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", published)

    assert catalog == {"catalog": [
        run_group("2026-11-24", ["24/11/26", "01/12/26", "08/12/26", "15/12/26", "22/12/26", "29/12/26", "05/01/27",
                                 "12/01/27"]),
        run_group("2026-11-17", ["17/11/26", "24/11/26", "01/12/26", "08/12/26", "15/12/26", "22/12/26", "29/12/26",
                                 "05/01/27"]),
        run_group("2026-11-03", ["03/11/26", "10/11/26", "17/11/26", "24/11/26", "01/12/26", "08/12/26", "15/12/26",
                                 "22/12/26"]),
    ]}


def test_runs_catalog_leaves_out_runs_not_yet_published(tmp_path: Path) -> None:
    """A run on disk whose layers are not in GeoServer would show "No layer found", so it is left out until they are."""
    (tmp_path / "sic_forecast_8w_2026-11-17.nc").touch()
    (tmp_path / "sic_forecast_8w_2026-11-24.nc").touch()

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", ["sic_forecast_week8_2026-11-24"])

    assert [run["name"] for run in catalog["catalog"]] == ["Forecast from 24/11/26"]


def test_runs_catalog_is_empty_before_the_first_forecast(tmp_path: Path) -> None:
    """With no forecast yet the folder opens empty."""
    assert sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", []) == {"catalog": []}
