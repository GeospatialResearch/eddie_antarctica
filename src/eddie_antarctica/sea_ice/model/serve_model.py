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
Publish the sea ice forecast to GeoServer as map layers: step 4 of the weekly pipeline.

The weekly layer names never change, so the layers Terria already shows follow the newest forecast. Every run, and
every run's observed week 1, is also kept under its own dated names for the runs folder, and each week's newest
forecast is stacked into one layer with a time dimension, for Terria's time slider. These are in their own workspace,
``RUNS_WORKSPACE``, so they don't pile up under Terria's "Static Files".
Each ERA5 input is published too, one weekly mean per week the model reads, in its own workspace, replaced by each
new run.
"""
import logging
import pathlib
import tempfile
import zipfile

import pandas as pd
import requests
import xarray as xr

from eddie import geoserver
from eddie.digitaltwin import setup_environment
from eddie_antarctica.config import EnvVariable
from eddie_antarctica.era5 import sic_data_from_era5, sic_data_from_nsidc
from eddie_antarctica.sea_ice.era5_inputs_layer import INPUTS_WORKSPACE, LOOKBACK_WEEKS, input_layer_name
from eddie_antarctica.sea_ice.model import sic_data_from_nc, sic_gnn_model, sic_to_nc
from eddie_antarctica.sea_ice.sea_ice_forecast_layer import (
    POLYGONS_LAYER, RUNS_MOSAIC, RUNS_WORKSPACE, cells_layer_name, diff_layer_name, forecast_run, layer_name,
    observed_layer_name, run_layer_name, timeline)

log = logging.getLogger(__name__)

# GeoServer ImageMosaic config: each granule's time is the one 8 digit date in its file name, YYYYMMDD.
MOSAIC_PROPERTIES = {
    "indexer.properties": "TimeAttribute=time\nSchema=*the_geom:Polygon,location:String,time:java.util.Date\n"
                          "PropertyCollectors=TimestampFileNameExtractorSPI[timeregex](time)\n",
    "timeregex.properties": "regex=[0-9]{8}\n",
}
# Turns the mosaic's time on for WMS, one listed time per week, which Terria shows as a time slider.
TIME_DIMENSION = ('<coverage><metadata><entry key="time"><dimensionInfo><enabled>true</enabled>'
                  '<presentation>LIST</presentation><units>ISO8601</units></dimensionInfo></entry></metadata>'
                  '</coverage>')


def add_forecast_to_geoserver(nc_path: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Publish each forecast week as two layers (``sea_ice_forecast_layer.layer_name``), which Run Analysis shows.

    The raw layer is the model output as it is. The other blends between the model's sea cells and has the land
    cut out of it.

    Parameters
    ----------
    nc_path : pathlib.Path
        A forecast written by ``sic_gnn_model.main``.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.display_gtiff`` cuts the blended layer with.
    """
    with xr.open_dataset(nc_path) as dataset:
        n_weeks = dataset.sizes["time"]
    # add_gtiff_to_geoserver copies the file into GeoServer's data dir, so the week GeoTIFFs are throwaway.
    with tempfile.TemporaryDirectory() as tmp_dir:
        for week in range(1, n_weeks + 1):
            smooth = sic_to_nc.display_gtiff(nc_path, pathlib.Path(tmp_dir) / f"{layer_name(week)}.tif", week - 1,
                                             nsidc_path)
            raw = sic_to_nc.nc_to_gtiff(nc_path, pathlib.Path(tmp_dir) / f"{layer_name(week, raw=True)}.tif", week - 1)
            for gtiff in (smooth, raw):
                geoserver.add_gtiff_to_geoserver(gtiff, geoserver.Workspaces.STATIC_FILES_WORKSPACE, gtiff.stem)


def add_runs_to_geoserver(directory: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Publish each forecast run's weeks as blended layers named for its week 1 date (``run_layer_name``), once.

    They are kept as whole percents (``sic_to_nc.percent_gtiff``), so a year of runs fits in a few hundred MB.

    A run is skipped when its last week's layer is already in GeoServer: that layer is published last. A run that
    can't be read is logged and skipped, so it doesn't hold back the runs after it. Values are whole percent (0 to 100),
     rounded down. The full-precision forecast is in the point chart.

    Once a run is published, or while there is no ``RUNS_MOSAIC`` yet, the timeline is stacked again
    (``add_runs_mosaic_to_geoserver``).

    Parameters
    ----------
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.display_gtiff`` cuts the layers with.
    """
    geoserver.create_workspace_if_not_exists(RUNS_WORKSPACE)
    published = set(geoserver.raster_layers.get_workspace_raster_layers(RUNS_WORKSPACE))
    new_run = False
    with tempfile.TemporaryDirectory() as tmp_dir:
        for forecast in sorted(directory.glob(sic_data_from_nc.FORECAST_GLOB)):
            n_weeks, week1 = forecast_run(forecast)
            if run_layer_name(n_weeks, week1) in published:
                continue
            try:
                for week in range(1, n_weeks + 1):
                    name = run_layer_name(week, week1)
                    gtiff = sic_to_nc.percent_gtiff(sic_to_nc.display_gtiff(
                        forecast, pathlib.Path(tmp_dir) / f"{name}.tif", week - 1, nsidc_path))
                    geoserver.add_gtiff_to_geoserver(gtiff, RUNS_WORKSPACE, gtiff.stem)
                new_run = True
            except (OSError, ValueError):
                log.warning("Sea ice forecast run %s not published", forecast, exc_info=True)
    if new_run or RUNS_MOSAIC not in published:
        add_runs_mosaic_to_geoserver(directory, nsidc_path)


def add_runs_mosaic_to_geoserver(directory: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Stack each forecast week into one layer, ``RUNS_MOSAIC``, with a time dimension: the date each week is valid on.

    Each week comes from the newest run covering it (``sea_ice_forecast_layer.timeline``), so the slider runs from
    the oldest run's week 1 to the newest run's last week with no gaps between runs. It is a GeoServer ImageMosaic of
    the same whole-percent layers the runs folder shows, one granule per week, which replaces the last one. A week
    that can't be read is logged and left out. A mosaic whose time can't be turned on is
    deleted, so the next publish builds it again.

    Parameters
    ----------
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.display_gtiff`` cuts the layers with.

    Raises
    ------
    requests.RequestException
        If GeoServer refuses the mosaic or its time dimension.
    """
    store = f"{geoserver.get_geoserver_url()}/workspaces/{RUNS_WORKSPACE}/coveragestores/{RUNS_MOSAIC}"
    auth = (EnvVariable.GEOSERVER_ADMIN_NAME, EnvVariable.GEOSERVER_ADMIN_PASSWORD)
    with tempfile.TemporaryDirectory() as tmp_dir:
        mosaic_zip = pathlib.Path(tmp_dir) / f"{RUNS_MOSAIC}.zip"
        granules = 0
        with zipfile.ZipFile(mosaic_zip, "w") as mosaic:
            for name, text in MOSAIC_PROPERTIES.items():
                mosaic.writestr(name, text)
            for date, forecast, week in timeline(directory.glob(sic_data_from_nc.FORECAST_GLOB)):
                try:
                    gtiff = sic_to_nc.percent_gtiff(sic_to_nc.display_gtiff(
                        forecast, pathlib.Path(tmp_dir) / f"{RUNS_MOSAIC}_{date:%Y%m%d}.tif", week, nsidc_path))
                except (OSError, ValueError):
                    log.warning("Week %s of %s left out of %s", week + 1, forecast, RUNS_MOSAIC, exc_info=True)
                    continue
                mosaic.write(gtiff, gtiff.name)
                granules += 1
        if not granules:
            return
        geoserver.create_workspace_if_not_exists(RUNS_WORKSPACE)
        if RUNS_MOSAIC in geoserver.raster_layers.get_workspace_raster_layers(RUNS_WORKSPACE):
            geoserver.raster_layers.delete_store(RUNS_MOSAIC, RUNS_WORKSPACE)
        with open(mosaic_zip, "rb") as payload:
            requests.put(f"{store}/file.imagemosaic", data=payload, params={"coverageName": RUNS_MOSAIC},
                         headers={"Content-type": "application/zip"}, auth=auth, timeout=600).raise_for_status()
    try:
        requests.put(f"{store}/coverages/{RUNS_MOSAIC}", data=TIME_DIMENSION, headers={"Content-type": "text/xml"},
                     auth=auth, timeout=60).raise_for_status()
    except requests.RequestException:
        # A mosaic without time draws every run on top of each other; with no mosaic the next publish rebuilds it.
        geoserver.raster_layers.delete_store(RUNS_MOSAIC, RUNS_WORKSPACE)
        raise


def add_observed_to_geoserver(forecast_dir: pathlib.Path, inputs_dir: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Publish each forecast run's week 1 as it was observed (``observed_layer_name``) and the forecast minus it, once.

    Week 1 is the seven days ending on its date. The observed layer is their mean on NSIDC's own 25 km grid, as
    measured (``sic_data_from_nsidc.observed_week_gtiff``); GeoServer reprojects it for display. The difference
    (``diff_layer_name``) needs one grid for both, so it is the forecast's own week 1 cells minus the same days as the
    model sees them, regridded to 1°, read from the first kept inputs folder that holds all seven. Neither is smoothed.
    The 1° forecast week 1 the difference subtracts (``cells_layer_name``) is published last. A run whose week 1
    isn't over yet waits.

    Parameters
    ----------
    forecast_dir : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    inputs_dir : pathlib.Path
        Where the weekly inputs task writes its ``sic_inputs_<last day>/`` folders and keeps the raw NSIDC files.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.cells_gtiff`` cuts the land out of the difference with.
    """
    geoserver.create_workspace_if_not_exists(RUNS_WORKSPACE)
    published = set(geoserver.raster_layers.get_workspace_raster_layers(RUNS_WORKSPACE))
    folders = sorted(inputs_dir.glob("sic_inputs_????-??-??"))
    with tempfile.TemporaryDirectory() as tmp_dir:
        for forecast in sorted(forecast_dir.glob(sic_data_from_nc.FORECAST_GLOB)):
            week1 = forecast_run(forecast)[1]
            name = observed_layer_name(week1)
            if cells_layer_name(week1) in published:
                continue
            try:
                observed = sic_data_from_nsidc.observed_week_gtiff(inputs_dir / "raw" / "nsidc", week1,
                                                                   pathlib.Path(tmp_dir) / f"{name}.tif")
            except (OSError, ValueError):
                log.warning("Observed sea ice for %s not published", week1, exc_info=True)
                continue
            if observed is None:
                continue
            observed = sic_to_nc.percent_gtiff(observed)
            for folder in (f for f in folders if f.name.removeprefix("sic_inputs_") >= week1):
                try:
                    with xr.open_dataset(folder / sic_gnn_model.LABEL_FILE) as inputs:
                        end = pd.Timestamp(week1)
                        # Whatever hour the days are stamped at, all of each of the seven dates.
                        days = inputs["sea_ice_concentration"].sel(
                            time=slice(end - pd.Timedelta(days=6), end + pd.Timedelta(hours=23, minutes=59)))
                        if days.sizes["time"] < 7:
                            continue
                        week = days.mean("time").expand_dims(time=[end]).rename(sic_to_nc.VARIABLE)
                        observed_nc = sic_to_nc.to_cf_netcdf(week, pathlib.Path(tmp_dir) / "observed_1deg.nc")
                    observed_cells = sic_to_nc.cells_gtiff(observed_nc, observed_nc.with_suffix(".tif"), 0, nsidc_path)
                    forecast_week1 = sic_to_nc.cells_gtiff(
                        forecast, pathlib.Path(tmp_dir) / f"{cells_layer_name(week1)}.tif", 0, nsidc_path)
                    diff = sic_to_nc.difference_gtiff(forecast_week1, observed_cells,
                                                      pathlib.Path(tmp_dir) / f"{diff_layer_name(week1)}.tif")
                    for gtiff in (observed, diff, sic_to_nc.percent_gtiff(forecast_week1)):
                        geoserver.add_gtiff_to_geoserver(gtiff, RUNS_WORKSPACE, gtiff.stem)
                    break
                except (OSError, ValueError):
                    log.warning("Observed sea ice in %s not published", folder, exc_info=True)


def add_inputs_to_geoserver(inputs_dir: pathlib.Path) -> None:
    """
    Publish each ERA5 input for each week the model reads as ``era5_<short name>_lag<n>`` in ``INPUTS_WORKSPACE``.

    The model averages its daily inputs into weeks and reads the last ``LOOKBACK_WEEKS``, so each layer is one
    week's mean, ``lag1`` the last week before the forecast.

    The names never change, so each run replaces the last run's layers.

    Parameters
    ----------
    inputs_dir : pathlib.Path
        An inputs folder written by ``main_sea_ice_inputs.main``.
    """
    geoserver.create_workspace_if_not_exists(INPUTS_WORKSPACE)
    with tempfile.TemporaryDirectory() as tmp_dir:
        for short, variable in sic_data_from_era5.ERA5_CDS_RENAME.items():
            # The land-sea mask never changes, so it is not a forecast input worth mapping.
            if short == "lsm":
                continue
            for lag in range(1, LOOKBACK_WEEKS + 1):
                layer = input_layer_name(short, lag)
                days = slice(-7 * lag, -7 * (lag - 1) or None)
                gtiff = sic_to_nc.nc_to_gtiff(inputs_dir / f"{variable}.nc", pathlib.Path(tmp_dir) / f"{layer}.tif",
                                              week=days, variable=variable)
                geoserver.add_gtiff_to_geoserver(gtiff, INPUTS_WORKSPACE, layer)


def add_cells_polygons_to_geoserver(nc_path: pathlib.Path) -> None:
    """
    Write week 1's model cells as polygons to the PostGIS table ``POLYGONS_LAYER`` and serve it from Static Files.

    The name never changes, so each run replaces the last run's table, and the layer follows it.

    Parameters
    ----------
    nc_path : pathlib.Path
        A forecast written by ``sic_gnn_model.main``.
    """
    cells = sic_to_nc.cells_polygons(nc_path, 0)
    cells.to_postgis(POLYGONS_LAYER, setup_environment.get_database(), if_exists="replace", index=False)
    workspace = geoserver.Workspaces.STATIC_FILES_WORKSPACE
    geoserver.create_datastore_layer(workspace, geoserver.create_main_db_store(workspace), POLYGONS_LAYER)
