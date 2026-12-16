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
Runs backend tasks using Celery. Allowing for multiple long-running tasks to complete in the background.
Allows the frontend to send tasks and retrieve status later.
"""
import logging
import pathlib
from typing import Optional

from celery import chain, signals
from celery.schedules import crontab
from celery.worker.consumer import Consumer
import geopandas as gpd

from eddie.digitaltwin.utils import setup_logging
from eddie.tasks import OnFailureStateTask, app
from eddie_antarctica.config import EnvVariable
from eddie_antarctica.era5 import sic_data_from_nsidc
from eddie_antarctica.sea_ice.inputs import land_mask_from_nsidc, main_sea_ice_inputs
from eddie_antarctica.sea_ice.model import serve_model, sic_gnn_model
from eddie_antarctica.sea_ice.model.sic_data_from_nc import latest_forecast, point_series
from eddie_antarctica.sea_ice.model.sic_data_from_raster import OBSERVED_COLUMN, TIME_COLUMN, _empty_series
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod
from eddie_antarctica.sea_ice.sea_ice_forecast_layer import timeline_series

setup_logging()
log = logging.getLogger(__name__)

# Run by the beat embedded in the worker (-B in celery_worker_entrypoint.sh), Monday 03:00 New Zealand time.
# ERA5T trails real time by about five days, so main_sea_ice_inputs' whole-week trim drops any partial week.
app.conf.timezone = "Pacific/Auckland"
app.conf.beat_schedule = {
    "weekly-sea-ice-forecast": {
        "task": "eddie_antarctica.tasks.refresh_sea_ice_forecast",
        "schedule": crontab(day_of_week="mon", hour=3, minute=0),
    },
}


@signals.worker_ready.connect
def on_startup(sender: Consumer, **_kwargs: None) -> None:  # pylint: disable=missing-param-doc
    """
    Initialise database, runs when Celery instance is ready.

    Parameters
    ----------
    sender : Consumer
        The Celery worker node instance
    """
    with sender.app.connection() as conn:
        # Gather area of interest from file.
        aoi_wkt = gpd.read_file("selected_polygon.geojson").to_crs(4326).geometry[0].wkt
        # Send a task to initialise this area of interest.
        # No instruction file: no base data to download, but the core still sets up its tables and GeoServer.
        # Then any forecast run on disk not yet in GeoServer is published, with no need to wait for a new forecast.
        sender.app.send_task("eddie.tasks.add_base_data_to_db", args=[aoi_wkt, None], connection=conn,
                             link=publish_sea_ice_runs.si())


@app.task(base=OnFailureStateTask)
def preprocess_sea_ice_inputs() -> str:
    """
    Fetch the latest NSIDC + ERA5 and write the sea ice model's weekly inputs.

    Returns
    -------
    str
        The written ``sic_inputs_<YYYY-MM-DD>/`` folder. A path, not data: Celery passes results as JSON through Redis.
    """
    return main_sea_ice_inputs.main(EnvVariable.SEA_ICE_INPUTS_DIR, EnvVariable.SIC_CLIMATOLOGY).as_posix()


@app.task(base=OnFailureStateTask)
def forecast_sea_ice(inputs_path: str) -> str:
    """
    Run the sea ice model on the inputs, write the forecast and publish its map layer, then its inputs' layers.

    The inputs are published last, so failing to publish them cannot stop the forecast or its own layers.

    Parameters
    ----------
    inputs_path : str
        The inputs folder ``preprocess_sea_ice_inputs`` returned.

    Returns
    -------
    str
        The written ``sic_forecast_<weeks>w_<week 1>.nc``, which the chart route now reads.
    """
    nc_path = sic_gnn_model.main(pathlib.Path(inputs_path), EnvVariable.SIC_MODEL_DIR, EnvVariable.FORECAST_NETCDF_DIR)
    serve_model.add_forecast_to_geoserver(nc_path, EnvVariable.SIC_MODEL_DIR / land_mask_from_nsidc.FILE_NAME)
    publish_sea_ice_runs()
    serve_model.add_inputs_to_geoserver(pathlib.Path(inputs_path))
    return nc_path.as_posix()


@app.task(base=OnFailureStateTask)
def publish_sea_ice_runs() -> None:
    """Publish every forecast run on disk, and its observed week 1, that GeoServer doesn't hold yet. Runs no model."""
    nsidc_path = EnvVariable.SIC_MODEL_DIR / land_mask_from_nsidc.FILE_NAME
    serve_model.add_runs_to_geoserver(EnvVariable.FORECAST_NETCDF_DIR, nsidc_path)
    serve_model.add_observed_to_geoserver(EnvVariable.FORECAST_NETCDF_DIR, EnvVariable.SEA_ICE_INPUTS_DIR, nsidc_path)


@app.task(base=OnFailureStateTask)
def refresh_sea_ice_forecast() -> None:
    """Fetch this week's inputs, then forecast from them. Beat schedules one task, so this one builds the chain."""
    chain(preprocess_sea_ice_inputs.s(), forecast_sea_ice.s()).delay()


@app.task(base=OnFailureStateTask)
def sea_ice_forecast_point_series(longitude: float, latitude: float, method: ChartMethod = ChartMethod.LINEAR,
                                  timeline: bool = False, run: Optional[str] = None) -> str:
    """
    Chart the newest forecast at a point, the timeline of each week's newest, or one run beside what was observed.

    The newest forecast is the latest in ``FORECAST_NETCDF_DIR``, else ``FORECAST_NETCDF_LATEST``.

    Parameters
    ----------
    longitude : float
        Clicked longitude in degrees.
    latitude : float
        Clicked latitude in degrees.
    method : ChartMethod
        ``LINEAR`` charts the blend the smoothed map draws, ``NEAREST`` the clicked model cell. A ``LINEAR`` chart
        is empty where the smoothed map cuts out land.
    timeline : bool
        True for ``sea_ice_forecast_layer.timeline_series``, as the timeline layer draws it.
    run : Optional[str]
        A run's week 1 date, ``YYYY-MM-DD``, already validated: chart that run, with what NSIDC observed each week
        as a third column, empty for weeks not yet observed. None charts the newest forecast.

    Returns
    -------
    str
        The CSV Terria plots: time, then concentration (then observed, for a run); just the header off the grid.
    """
    nsidc_path = EnvVariable.SIC_MODEL_DIR / land_mask_from_nsidc.FILE_NAME
    # Celery's JSON serialiser delivers the member as its plain string value, so restore the member.
    if timeline:
        series = timeline_series(longitude, latitude, EnvVariable.FORECAST_NETCDF_DIR, ChartMethod(method), nsidc_path)
    elif run is None:
        forecast = latest_forecast(EnvVariable.FORECAST_NETCDF_DIR) or EnvVariable.FORECAST_NETCDF_LATEST
        series = point_series(longitude, latitude, forecast, ChartMethod(method), nsidc_path=nsidc_path)
    else:
        forecast = min(EnvVariable.FORECAST_NETCDF_DIR.glob(f"sic_forecast_*w_{run}.nc"), default=None)
        series = _empty_series() if forecast is None else point_series(longitude, latitude, forecast,
                                                                       ChartMethod(method), nsidc_path=nsidc_path)
        raw_dir = EnvVariable.SEA_ICE_INPUTS_DIR / "raw" / "nsidc"
        series[OBSERVED_COLUMN] = [sic_data_from_nsidc.observed_week_at(raw_dir, time[:10], longitude, latitude)
                                   for time in series[TIME_COLUMN]]
    return series.to_csv(index=False)
