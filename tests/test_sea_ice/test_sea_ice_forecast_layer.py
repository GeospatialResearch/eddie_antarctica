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
import datetime
import json
import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest
import xarray as xr

from eddie_antarctica.sea_ice import sea_ice_forecast_layer
from eddie_antarctica.sea_ice.model import sic_to_nc
from eddie_antarctica.sea_ice.model.sic_data_from_nc import point_series
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod
from tests.test_sea_ice.test_model.test_sic_to_nc import INPUT_TIMES, encoded_forecast, model_inputs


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


# 20:14:05 UTC on 01/12/2026, which is 09:14:05 AM on 02/12/2026 in New Zealand (NZDT).
RUN_MTIME = 1796156045


@pytest.fixture(autouse=True)
def runs_never_go_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the fixed run times above from reading as a stopped forecast; the staleness test sets its own limit."""
    monkeypatch.setattr(sea_ice_forecast_layer, "STALE_AFTER", datetime.timedelta.max)


RAN = "This forecast was run on 02/12/2026 at 09:14:05 AM"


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
    return {"type": "group", "name": f"Forecast from {dates[0]}", "description": RAN, "members": [{
        "type": "wms",
        "name": f"Sea Ice Forecast on {date} (run 02/12/26 09:14 AM)",
        "description": RAN,
        "url": f"http://gs:8088/geoserver/sea_ice_runs/sic_forecast_week{week}_{week1}/wms",
        "layers": f"sic_forecast_week{week}_{week1}",
        "styles": "sic_forecast_8w_percent",
        "crs": "EPSG:4326",
        "supportsGetTimeseries": True,
        "getFeatureInfoUrl": "http://be:5000/sea-ice-forecast-timeseries",
        "getFeatureInfoParameters": {"interpolations": "bilinear", "run": week1},
    } for week, date in enumerate(dates, start=1)]}


def test_runs_catalog_lists_every_published_run_newest_first_each_by_its_own_dates(tmp_path: Path) -> None:
    """Each run is headed by its week 1 date and numbers its own weeks; a skipped week leaves a gap; weeks chart."""
    for week1 in ("2026-11-03", "2026-11-17", "2026-11-24"):
        (tmp_path / f"sic_forecast_8w_{week1}.nc").touch()
        os.utime(tmp_path / f"sic_forecast_8w_{week1}.nc", (RUN_MTIME, RUN_MTIME))
    published = [f"sic_forecast_week8_{week1}" for week1 in ("2026-11-03", "2026-11-17", "2026-11-24")]

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", published, tmp_path, "http://be:5000")

    assert catalog == {"catalog": [
        run_group("2026-11-24", ["24/11/26", "01/12/26", "08/12/26", "15/12/26", "22/12/26", "29/12/26", "05/01/27",
                                 "12/01/27"]),
        run_group("2026-11-17", ["17/11/26", "24/11/26", "01/12/26", "08/12/26", "15/12/26", "22/12/26", "29/12/26",
                                 "05/01/27"]),
        run_group("2026-11-03", ["03/11/26", "10/11/26", "17/11/26", "24/11/26", "01/12/26", "08/12/26", "15/12/26",
                                 "22/12/26"]),
    ]}


def test_a_run_says_when_it_was_run_in_new_zealand_time(tmp_path: Path) -> None:
    """The run's group and every week say when its file was written, in New Zealand winter time with AM/PM."""
    path = tmp_path / "sic_forecast_8w_2026-11-24.nc"
    path.touch()
    os.utime(path, (1782893645, 1782893645))  # 08:14:05 UTC on 01/07/2026, NZST (+12)

    run, = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", ["sic_forecast_week8_2026-11-24"],
                                               tmp_path, "http://be:5000")["catalog"]

    ran = "This forecast was run on 01/07/2026 at 08:14:05 PM"
    assert {run["description"]} | {member["description"] for member in run["members"]} == {ran}


def test_the_newest_run_says_the_weekly_forecast_has_stopped_once_it_is_too_old(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the newest run is flagged, once its week 1 is older than STALE_AFTER, however recently it was rewritten."""
    monkeypatch.setattr(sea_ice_forecast_layer, "STALE_AFTER", datetime.timedelta(days=8))
    now = datetime.datetime.now()

    def runs(week1_age_days: int, file_age_days: int) -> List[Dict[str, Any]]:
        """Catalog a newest run with this week 1 and file age, after a run a week older."""
        directory = tmp_path / f"{week1_age_days}-{file_age_days}"
        directory.mkdir()
        published = []
        for week1_age, file_age in ((week1_age_days + 7, file_age_days + 7), (week1_age_days, file_age_days)):
            week1 = f"{now - datetime.timedelta(days=week1_age):%Y-%m-%d}"
            mtime = (now - datetime.timedelta(days=file_age)).timestamp()
            (directory / f"sic_forecast_8w_{week1}.nc").touch()
            os.utime(directory / f"sic_forecast_8w_{week1}.nc", (mtime, mtime))
            published.append(f"sic_forecast_week8_{week1}")
        catalog = sea_ice_forecast_layer.runs_catalog(directory, "http://gs:8088", published, directory,
                                                      "http://be:5000")
        return catalog["catalog"]

    # Fresh; not run for 9 days; stalled inputs, the Monday run rewrote an old week 1 this morning.
    fresh, not_run, stalled = (runs(*ages) for ages in ((7, 0), (9, 9), (21, 0)))

    assert [[run["name"].endswith(" (out of date)") for run in catalog] for catalog in (fresh, not_run, stalled)] == [
        [False, False], [True, False], [True, False]]
    assert stalled[0]["description"].startswith("<strong>This is the newest forecast, and it is out of date.")


def test_runs_catalog_leaves_out_runs_not_yet_published(tmp_path: Path) -> None:
    """A run on disk whose layers are not in GeoServer would show "No layer found", so it is left out until they are."""
    (tmp_path / "sic_forecast_8w_2026-11-17.nc").touch()
    (tmp_path / "sic_forecast_8w_2026-11-24.nc").touch()

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", ["sic_forecast_week8_2026-11-24"],
                                                  tmp_path, "http://be:5000")

    assert [run["name"] for run in catalog["catalog"]] == ["Forecast from 24/11/26"]


def test_runs_catalog_is_empty_before_the_first_forecast(tmp_path: Path) -> None:
    """With no forecast yet the folder opens empty."""
    assert sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", [], tmp_path,
                                               "http://be:5000") == {"catalog": []}


def test_a_run_whose_week_1_has_been_observed_shows_the_observed_week_and_the_forecast_minus_it_first(
        tmp_path: Path) -> None:
    """Week 1 beside what was then observed is the hindcast; a run not yet observed has no such items."""
    for week1 in ("2026-11-17", "2026-11-24"):
        (tmp_path / f"sic_forecast_8w_{week1}.nc").touch()
        os.utime(tmp_path / f"sic_forecast_8w_{week1}.nc", (RUN_MTIME, RUN_MTIME))
    published = ["sic_forecast_week8_2026-11-17", "sic_forecast_week8_2026-11-24", "sic_observed_2026-11-17",
                 "sic_diff_2026-11-17"]
    (tmp_path / "raw" / "nsidc").mkdir(parents=True)
    for day in ("20261116", "20261117"):  # the week's last day says when it was downloaded
        (tmp_path / "raw" / "nsidc" / f"sic_pss25_{day}_F17_icdr_v04r00.nc").touch()
    os.utime(tmp_path / "raw" / "nsidc" / "sic_pss25_20261117_F17_icdr_v04r00.nc", (RUN_MTIME, RUN_MTIME))

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", published, tmp_path, "http://be:5000")

    assert [run["members"][0]["name"] for run in catalog["catalog"]] == [
        "Sea Ice Forecast on 24/11/26 (run 02/12/26 09:14 AM)", "Observed (17/11/26)"]
    downloaded = " Observed data downloaded on 02/12/2026 at 09:14:05 AM."
    assert catalog["catalog"][1]["members"][:3] == [{
        "type": "wms",
        "name": "Observed (17/11/26)",
        "description": "What the NSIDC satellites measured in the week ending 17/11/2026: the average of its 7 daily "
                       "sea ice concentrations on NSIDC's own 25 km grid, exactly as measured, coloured like the "
                       f"forecast to compare with this run's week 1.{downloaded}",
        "url": "http://gs:8088/geoserver/sea_ice_runs/sic_observed_2026-11-17/wms",
        "layers": "sic_observed_2026-11-17",
        "styles": "sic_forecast_8w_percent",
        "crs": "EPSG:4326",
    }, {
        "type": "wms",
        "name": "Forecast minus observed (17/11/26)",
        "description": "This run's forecast for the week ending 17/11/2026 minus what was observed, on the model's "
                       "1° cells (NSIDC regridded as the model sees it), in percentage points: blue where the forecast "
                       f"had too much ice, red where it had too little, clear within 5 points. {RAN}.{downloaded}",
        "url": "http://gs:8088/geoserver/sea_ice_runs/sic_diff_2026-11-17/wms",
        "layers": "sic_diff_2026-11-17",
        "styles": "sic_forecast_diff",
        "crs": "EPSG:4326",
    }, {
        "type": "wms",
        "name": "Sea Ice Forecast on 17/11/26 (run 02/12/26 09:14 AM)",
        "description": RAN,
        "url": "http://gs:8088/geoserver/sea_ice_runs/sic_forecast_week1_2026-11-17/wms",
        "layers": "sic_forecast_week1_2026-11-17",
        "styles": "sic_forecast_8w_percent",
        "crs": "EPSG:4326",
        "supportsGetTimeseries": True,
        "getFeatureInfoUrl": "http://be:5000/sea-ice-forecast-timeseries",
        "getFeatureInfoParameters": {"interpolations": "bilinear", "run": "2026-11-17"},
    }]
    assert len(catalog["catalog"][1]["members"]) == 10


def test_the_1_degree_forecast_the_difference_subtracts_follows_it(tmp_path: Path) -> None:
    """Once published, the run's week 1 on the model's own cells sits right after the difference."""
    (tmp_path / "sic_forecast_8w_2026-11-17.nc").touch()
    os.utime(tmp_path / "sic_forecast_8w_2026-11-17.nc", (RUN_MTIME, RUN_MTIME))
    published = ["sic_forecast_week8_2026-11-17", "sic_observed_2026-11-17", "sic_diff_2026-11-17",
                 "sic_cells_2026-11-17"]

    catalog = sea_ice_forecast_layer.runs_catalog(tmp_path, "http://gs:8088", published, tmp_path, "http://be:5000")
    members = catalog["catalog"][0]["members"]

    assert [member["layers"] for member in members[:4]] == [
        "sic_observed_2026-11-17", "sic_diff_2026-11-17", "sic_cells_2026-11-17", "sic_forecast_week1_2026-11-17"]
    assert members[2]["name"] == "Forecast on 1° cells (17/11/26)"
    assert members[2]["styles"] == "sic_forecast_8w_percent"
    # Only the forecast weeks chart: Observed, the difference and the 1° cells don't.
    assert [member.get("supportsGetTimeseries", False) for member in members[:4]] == [False, False, False, True]


def test_each_week_on_the_timeline_comes_from_the_newest_run_that_covers_it() -> None:
    """
    A run covers the weeks from its own week 1 up to the next run's week 1; the newest run covers all its weeks.

    So a missed run is filled from the run before it, and runs whose dates don't line up never overlap.
    """
    runs = [Path(f"sic_forecast_8w_{week1}.nc") for week1 in ("2024-01-08", "2024-01-01", "2024-01-03", "2024-01-24")]

    timeline = sea_ice_forecast_layer.timeline(runs)

    day = datetime.date
    assert timeline[:5] == [(day(2024, 1, 1), runs[1], 0), (day(2024, 1, 3), runs[2], 0),
                            (day(2024, 1, 8), runs[0], 0), (day(2024, 1, 15), runs[0], 1), (day(2024, 1, 22), runs[0], 2)]
    assert timeline[5:] == [(datetime.date(2024, 1, 24) + datetime.timedelta(weeks=week), runs[3], week)
                            for week in range(8)]


def test_the_timeline_chart_strings_the_newest_forecast_for_each_week_together(tmp_path: Path) -> None:
    """A click on the timeline layer charts one line: each week as the newest run covering it forecast it."""
    older = sic_to_nc.forecast_to_nc(encoded_forecast() + 0.05, model_inputs().assign_coords(
        time=INPUT_TIMES - pd.Timedelta(weeks=1)), tmp_path)
    newer = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)

    series = sea_ice_forecast_layer.timeline_series(30.3, -42.0, tmp_path, ChartMethod.NEAREST)

    from_older = point_series(30.3, -42.0, older, ChartMethod.NEAREST)
    from_newer = point_series(30.3, -42.0, newer, ChartMethod.NEAREST)
    assert series.to_csv(index=False) == pd.concat([from_older[:1], from_newer]).to_csv(index=False)


def test_a_run_that_cant_be_read_is_left_out_of_the_timeline_chart(tmp_path: Path) -> None:
    """One broken file would otherwise break every timeline chart."""
    (tmp_path / "sic_forecast_8w_2023-12-18.nc").write_text("not a NetCDF file")
    newer = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)

    series = sea_ice_forecast_layer.timeline_series(30.3, -42.0, tmp_path, ChartMethod.NEAREST)

    assert series.to_csv(index=False) == point_series(30.3, -42.0, newer, ChartMethod.NEAREST).to_csv(index=False)
