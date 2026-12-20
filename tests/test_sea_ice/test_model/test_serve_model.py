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
"""Tests for publishing the weekly forecast's map layers."""
import importlib
from pathlib import Path
import re
import sys
import types
from typing import Any, Dict, Iterator, List
import zipfile

import geopandas as gpd
import numpy as np
import pandas as pd
import pyproj
import pytest
import rasterio as rio
import requests
import xarray as xr

from eddie_antarctica.era5 import sic_data_from_era5
from eddie_antarctica.sea_ice.model import sic_to_nc
from tests.test_sea_ice.test_inputs.test_main_sea_ice_inputs import daily
from tests.test_era5.test_sic_data_from_nsidc import XY, cdr_file
from tests.test_sea_ice.test_model.test_sic_to_nc import (
    INPUT_TIMES, LATITUDES, LONGITUDES, N_WEEKS, encoded_forecast, model_inputs, node, nsidc_mask)

SERVE_MODEL = "eddie_antarctica.sea_ice.model.serve_model"


@pytest.fixture(name="published")
def fixture_published(monkeypatch: pytest.MonkeyPatch) -> Iterator[Dict[str, List[float]]]:
    """
    Stand in for ``eddie.geoserver`` and the database, which need a live GeoServer, PostGIS and their env vars.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Installs the stand-in.

    Yields
    ------
    Dict[str, List[float]]
        ``{layer name: values at (10, -41) and (30.3, -42)}``, in publishing order, read while the GeoTIFF still exists.
        Its names are also what the stand-in lists as already in GeoServer. A database layer is
        ``{layer name: [workspace, store]}``. The stand-in also keeps each layer's
        workspace (``workspaces``), the workspaces it was asked to create (``created``) and the stores it deleted
        (``deleted``).
    """
    published = {}
    workspaces = {}
    created = []
    deleted = []

    def add_gtiff_to_geoserver(gtiff_path: Path, workspace: str, layer: str) -> None:
        workspaces[layer] = workspace
        with rio.open(gtiff_path) as raster:
            points = [(10.0, -41.0), (30.3, -42.0)]
            if raster.crs.to_epsg() != 4326:  # the observed week stays on NSIDC's polar grid
                to_raster = pyproj.Transformer.from_crs(4326, raster.crs, always_xy=True)
                points = list(zip(*to_raster.transform(*zip(*points))))
            published[layer] = [float(value[0]) for value in raster.sample(points)]

    stub = types.SimpleNamespace(
        add_gtiff_to_geoserver=add_gtiff_to_geoserver,
        create_workspace_if_not_exists=created.append,
        workspaces=workspaces,
        created=created,
        deleted=deleted,
        get_geoserver_url=lambda: "http://geoserver:8080/geoserver/rest",
        raster_layers=types.SimpleNamespace(get_workspace_raster_layers=lambda _workspace: list(published),
                                            delete_store=lambda store, workspace: deleted.append((workspace, store))),
        Workspaces=types.SimpleNamespace(STATIC_FILES_WORKSPACE="static_files"),
        create_main_db_store=lambda workspace: f"{workspace}_db",
        create_datastore_layer=lambda workspace, store, layer: published.update({layer: [workspace, store]}))
    monkeypatch.setitem(sys.modules, "eddie.geoserver", stub)
    # The database engine reads the core's env vars as it is imported.
    database = types.SimpleNamespace(get_database=lambda: "engine")
    monkeypatch.setitem(sys.modules, "eddie.digitaltwin.setup_environment", database)
    monkeypatch.setattr(importlib.import_module("eddie.digitaltwin"), "setup_environment", database, raising=False)
    # EnvVariable reads every env var as it is imported.
    monkeypatch.setitem(sys.modules, "eddie_antarctica.config", types.SimpleNamespace(
        EnvVariable=types.SimpleNamespace(GEOSERVER_ADMIN_NAME="admin", GEOSERVER_ADMIN_PASSWORD="geoserver")))
    # No test reaches a real GeoServer; tests that read what was sent use the ``puts`` fixture.
    monkeypatch.setattr(requests, "put", lambda *_args, **_kwargs: pytest.fail("PUT sent without the puts fixture"))
    # Once anything has imported the real module, ``from eddie import geoserver`` reads the package attribute.
    monkeypatch.setattr(importlib.import_module("eddie"), "geoserver", stub, raising=False)
    sys.modules.pop(SERVE_MODEL, None)
    yield published
    sys.modules.pop(SERVE_MODEL, None)


def test_the_forecast_run_publishes_every_week_layer(published: Dict[str, List[float]], tmp_path: Path) -> None:
    """
    The weekly run publishes every week's layer, blank on land, and its raw twin, which is the model output as it is.

    Run Analysis only points at these layers, so it shows the newest forecast with no redraw.
    """
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)

    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))

    importlib.import_module(SERVE_MODEL).add_forecast_to_geoserver(nc_path, nsidc_path)

    forecast = encoded_forecast().astype("float32")
    layers = [f"sic_forecast_week{week}{suffix}" for week in range(1, N_WEEKS + 1) for suffix in ("", "_raw")]
    assert list(published) == layers
    assert set(sys.modules["eddie.geoserver"].workspaces.values()) == {"static_files"}
    assert np.isnan([published[layer][0] for layer in layers[::2]]).all()
    np.testing.assert_allclose([published[layer][1] for layer in layers[::2]], forecast[node(30, -42.0)], atol=2e-3)
    assert [published[layer] for layer in layers[1::2]] == [
        [week[node(10, -41.0)], week[node(30, -42.0)]] for week in forecast.T]


@pytest.mark.usefixtures("puts")
def test_every_run_on_disk_gets_its_own_dated_layers(published: Dict[str, List[float]], tmp_path: Path) -> None:
    """Runs never published, such as last week's before this was added, are published under their week 1 date too."""
    old = encoded_forecast() + 0.05
    sic_to_nc.forecast_to_nc(old, model_inputs().assign_coords(time=INPUT_TIMES - pd.Timedelta(weeks=1)), tmp_path)
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))

    importlib.import_module(SERVE_MODEL).add_runs_to_geoserver(nc_path.parent, nsidc_path)

    old_layers = [f"sic_forecast_week{week}_2023-12-25" for week in range(1, N_WEEKS + 1)]
    assert list(published) == old_layers + [
        f"sic_forecast_week{week}_2024-01-01" for week in range(1, N_WEEKS + 1)]
    # Kept as whole percents, 255 on land, to keep each layer small.
    assert [published[layer][0] for layer in old_layers] == [255] * N_WEEKS
    # Rounded down, so the colour band is the same as the unrounded value's. The blend moves the value a little.
    np.testing.assert_allclose([published[layer][1] for layer in old_layers],
                               np.floor(old.astype("float32")[node(30, -42.0)] * 100), atol=1)
    # In their own workspace, which Terria doesn't list under Static Files; the newest forecast stays there.
    stub = sys.modules["eddie.geoserver"]
    assert "sea_ice_runs" in stub.created
    assert set(stub.workspaces.values()) == {"sea_ice_runs"}


@pytest.mark.usefixtures("puts")
def test_a_run_already_published_is_not_published_again(published: Dict[str, List[float]], tmp_path: Path) -> None:
    """A run's last week is published last, so once it is in GeoServer the whole run is."""
    sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs().assign_coords(time=INPUT_TIMES - pd.Timedelta(weeks=1)),
                             tmp_path)
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))
    published[f"sic_forecast_week{N_WEEKS}_2023-12-25"] = []

    importlib.import_module(SERVE_MODEL).add_runs_to_geoserver(nc_path.parent, nsidc_path)

    assert [layer for layer in published if layer.endswith("_2023-12-25")] == [f"sic_forecast_week{N_WEEKS}_2023-12-25"]


@pytest.mark.usefixtures("puts")
def test_an_unreadable_run_is_logged_and_the_runs_after_it_still_published(
        published: Dict[str, List[float]], tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A broken file would otherwise fail the task, and every later run, again each week."""
    (tmp_path / "sic_forecast_8w_2023-12-18.nc").write_text("not a NetCDF file")
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))

    importlib.import_module(SERVE_MODEL).add_runs_to_geoserver(nc_path.parent, nsidc_path)

    assert f"sic_forecast_week{N_WEEKS}_2024-01-01" in published
    assert "sic_forecast_week1_2023-12-18" not in published
    assert "sic_forecast_8w_2023-12-18.nc" in caplog.text


@pytest.fixture(name="puts")
def fixture_puts(published: Dict[str, List[float]],  # pylint: disable=unused-argument
                 monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> List[Dict[str, Any]]:
    """
    Record the PUTs sent to GeoServer's REST API, which ``add_gtiff_to_geoserver`` doesn't cover.

    Parameters
    ----------
    published : Dict[str, List[float]]
        Installed first, so this stand-in replaces its refusing one.
    monkeypatch : pytest.MonkeyPatch
        Installs the stand-in for ``requests.put``.
    tmp_path : pathlib.Path
        Where an uploaded zip is unpacked, since the file it was read from is gone once the upload returns.

    Returns
    -------
    List[Dict[str, Any]]
        Each PUT's ``url`` and ``params``, and its ``files`` (an uploaded zip, unpacked) or ``body`` (text).
    """
    puts = []

    def put(url: str, data: Any, **kwargs: Any) -> requests.Response:
        sent = {"url": url, "params": kwargs.get("params")}
        if isinstance(data, str):
            sent["body"] = data
        else:
            unpacked = tmp_path / "uploaded" / str(len(puts))
            with zipfile.ZipFile(data) as upload:
                upload.extractall(unpacked)
            sent["files"] = unpacked
        puts.append(sent)
        response = requests.Response()
        response.status_code = 500 if sent["url"].endswith("/coverages/refuse") else 200
        return response

    monkeypatch.setattr(requests, "put", put)
    return puts


def test_each_weeks_newest_forecast_is_stacked_into_one_layer_with_a_time_slider(
        published: Dict[str, List[float]], puts: List[Dict[str, Any]], tmp_path: Path) -> None:
    """
    Each week on the timeline is one dated granule of an ImageMosaic, from the newest run covering it.

    So Terria shows one layer with a time slider: past weeks as their newest run forecast them, then the newest run.
    """
    old = encoded_forecast() + 0.05
    sic_to_nc.forecast_to_nc(old, model_inputs().assign_coords(time=INPUT_TIMES - pd.Timedelta(weeks=1)), tmp_path)
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))

    importlib.import_module(SERVE_MODEL).add_runs_to_geoserver(nc_path.parent, nsidc_path)

    store = "http://geoserver:8080/geoserver/rest/workspaces/sea_ice_runs/coveragestores/sic_forecast_timeline"
    assert [put["url"] for put in puts] == [f"{store}/file.imagemosaic",
                                            f"{store}/coverages/sic_forecast_timeline"]
    assert puts[0]["params"] == {"coverageName": "sic_forecast_timeline"}
    assert "sea_ice_runs" in sys.modules["eddie.geoserver"].created
    granules = sorted(puts[0]["files"].glob("*.tif"))
    new_weeks = pd.date_range("2024-01-01", periods=N_WEEKS, freq="7D")
    assert [granule.name for granule in granules] == ["sic_forecast_timeline_20231225.tif"] + [
        f"sic_forecast_timeline_{week:%Y%m%d}.tif" for week in new_weeks]
    # GeoServer reads each granule's time from the one match of this regex in its name; no match is no granule.
    regex = (puts[0]["files"] / "timeregex.properties").read_text().strip().removeprefix("regex=")
    assert [re.findall(regex, granule.name) for granule in granules] == [["20231225"]] + [
        [f"{week:%Y%m%d}"] for week in new_weeks]
    assert "TimestampFileNameExtractorSPI[timeregex]" in (puts[0]["files"] / "indexer.properties").read_text()
    # Each granule is that run's own week layer, as its runs folder shows it: the old run's week 2 onwards is
    # superseded by the new run.
    layers = ["sic_forecast_week1_2023-12-25"] + [f"sic_forecast_week{week}_2024-01-01" for week in range(1, N_WEEKS + 1)]
    for granule, layer in zip(granules, layers):
        with rio.open(granule) as raster:
            assert [float(value[0]) for value in raster.sample([(10.0, -41.0), (30.3, -42.0)])] == published[layer]
    assert '<entry key="time"><dimensionInfo><enabled>true</enabled>' in puts[1]["body"]


def test_the_stack_is_rebuilt_with_a_new_run_and_left_alone_without_one(
        published: Dict[str, List[float]], puts: List[Dict[str, Any]], tmp_path: Path) -> None:
    """With no new run the stack stays as it is; a new run replaces it, with the whole timeline in it."""
    sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs().assign_coords(time=INPUT_TIMES - pd.Timedelta(weeks=1)),
                             tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))
    published.update({f"sic_forecast_week{N_WEEKS}_2023-12-25": [], "sic_forecast_timeline": []})
    serve_model = importlib.import_module(SERVE_MODEL)

    serve_model.add_runs_to_geoserver(tmp_path, nsidc_path)
    assert not puts

    sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    serve_model.add_runs_to_geoserver(tmp_path, nsidc_path)

    assert sys.modules["eddie.geoserver"].deleted == [("sea_ice_runs", "sic_forecast_timeline")]
    assert len(list(puts[0]["files"].glob("*.tif"))) == 1 + N_WEEKS


def test_a_stack_whose_time_cant_be_turned_on_is_deleted_to_be_built_again(
        published: Dict[str, List[float]], puts: List[Dict[str, Any]], tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Left in place, it would draw every run on top of each other until the next run."""
    sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))
    serve_model = importlib.import_module(SERVE_MODEL)
    monkeypatch.setattr(serve_model, "RUNS_MOSAIC", "refuse")

    with pytest.raises(requests.HTTPError):
        serve_model.add_runs_mosaic_to_geoserver(tmp_path, nsidc_path)

    assert len(puts) == 2
    assert sys.modules["eddie.geoserver"].deleted == [("sea_ice_runs", "refuse")]


def inputs_folder(inputs_dir: Path, last_day: str) -> Path:
    """
    Write one ``sic_inputs_<last day>/`` folder's daily concentration, ten days ending on ``last_day``.

    Parameters
    ----------
    inputs_dir : pathlib.Path
        Where the weekly inputs task writes its folders.
    last_day : str
        The last input day, ``YYYY-MM-DD``.

    Returns
    -------
    pathlib.Path
        The folder: ``day * 0.05 + node * 1e-4``, day 0 to 9.
    """
    days = pd.date_range(end=last_day, periods=10)
    nodes = np.arange(LATITUDES.size * LONGITUDES.size).reshape(LATITUDES.size, LONGITUDES.size)
    values = np.arange(days.size)[:, None, None] * 0.05 + nodes[None] * 1e-4
    folder = inputs_dir / f"sic_inputs_{last_day}"
    folder.mkdir(parents=True)
    xr.Dataset({"sea_ice_concentration": (("time", "lat", "lon"), values.astype("float32"))},
               coords={"time": days, "lat": LATITUDES, "lon": LONGITUDES},
               ).to_netcdf(folder / "sea_ice_concentration.nc")
    return folder


def test_each_runs_week_1_is_published_as_observed_and_beside_its_forecast_once_its_seven_days_are_in(
        published: Dict[str, List[float]], tmp_path: Path) -> None:
    """
    A run's week 1 is the seven days ending on its week 1 date; their mean, the forecast minus it and that forecast are
    published once.

    The inputs folder ends a day late, so its last seven days are not that week. The newest run's week 1 is not over.
    The oldest run's 1° forecast, published last, is already in GeoServer, so nothing of it is published again.
    """
    for weeks_back in (2, 1, 0):
        sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs().assign_coords(
            time=INPUT_TIMES - pd.Timedelta(weeks=weeks_back)), tmp_path)
    inputs_folder(tmp_path / "inputs", "2023-12-26")
    (tmp_path / "inputs" / "raw" / "nsidc").mkdir(parents=True)
    for day in pd.date_range("2023-12-13", "2023-12-26"):  # NSIDC's own files: 0.3 everywhere, as measured
        cdr_file(tmp_path / "inputs" / "raw" / "nsidc", f"{day:%Y-%m-%d}", np.full((XY.size, XY.size), 0.3))
    published["sic_cells_2023-12-18"] = []
    nsidc_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -41.0, -41.0)]))

    importlib.import_module(SERVE_MODEL).add_observed_to_geoserver(tmp_path, tmp_path / "inputs", nsidc_path)

    assert list(published) == ["sic_cells_2023-12-18", "sic_observed_2023-12-25", "sic_diff_2023-12-25",
                               "sic_cells_2023-12-25"]
    assert published["sic_diff_2023-12-25"][0] == sic_to_nc.DIFF_NODATA
    # The observed layer is NSIDC's own week, whole percents like the runs' layers.
    assert published["sic_observed_2023-12-25"] == [255, 30]  # (10, -41) is off the test's NSIDC grid
    # The difference is against the same week as the model sees it: 19..25 December are days 2 to 8 of the
    # folder, mean day 5, cell by cell, neither blended.
    observed = 0.25 + node(30, -42.0) * 1e-4
    week1 = encoded_forecast().astype("float32")[node(30, -42.0), 0]
    assert published["sic_diff_2023-12-25"][1] == np.round((week1 - np.float32(observed)) * 100)
    # The forecast it subtracts from is published too, untouched but for the whole percents.
    assert published["sic_cells_2023-12-25"][1] == np.floor(week1 * 100 + 1e-3)
    # Beside their run's layers, out of Terria's Static Files.
    stub = sys.modules["eddie.geoserver"]
    assert stub.created == ["sea_ice_runs"]
    assert set(stub.workspaces.values()) == {"sea_ice_runs"}


def test_the_inputs_run_publishes_each_week_the_model_reads_of_each_era5_field_in_its_own_workspace(
        published: Dict[str, List[float]], tmp_path: Path) -> None:
    """The weekly run publishes the 4 weekly means of each ERA5 input the model reads, newest as lag1."""
    days = pd.date_range("2025-06-03", periods=28)
    for index, name in enumerate(sic_data_from_era5.ERA5_VARS):
        daily(name, days, 100.0 * index).to_netcdf(tmp_path / f"{name}.nc")

    importlib.import_module(SERVE_MODEL).add_inputs_to_geoserver(tmp_path)

    shorts = ["u10", "v10", "t2m", "msl", "tp", "sst"]
    layers = [f"era5_{short}_lag{lag}" for short in shorts for lag in (1, 2, 3, 4)]
    assert list(published) == layers
    # Each layer is one week's mean of days 0..27: lag1 is days 21..27 (mean 24), lag4 days 0..6 (mean 3).
    assert [published[layer] for layer in layers] == [
        [100.0 * index + 24 - 7 * (lag - 1)] * 2 for index in range(6) for lag in (1, 2, 3, 4)]
    stub = sys.modules["eddie.geoserver"]
    assert stub.created == ["sea_ice_inputs"]
    assert {stub.workspaces[layer] for layer in layers} == {"sea_ice_inputs"}


def test_the_forecast_run_replaces_its_week_1_cells_as_a_database_layer(
        published: Dict[str, List[float]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Week 1's cells replace last run's table of the same name, served from the static files' database store."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    written = []
    monkeypatch.setattr(gpd.GeoDataFrame, "to_postgis",
                        lambda cells, name, engine, **kwargs: written.append((len(cells), name, engine, kwargs)))

    importlib.import_module(SERVE_MODEL).add_cells_polygons_to_geoserver(nc_path)

    assert written == [(len(sic_to_nc.cells_polygons(nc_path, 0)), "sic_forecast_week1_polygons", "engine",
                        {"if_exists": "replace", "index": False})]
    assert published == {"sic_forecast_week1_polygons": ["static_files", "static_files_db"]}
