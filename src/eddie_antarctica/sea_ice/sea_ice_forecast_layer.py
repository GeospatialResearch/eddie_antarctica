"""
The plain functions behind the sea ice forecast WPS process, kept free of Celery and env vars so they test alone.

Each forecast run publishes every week as its own stable layer (``serve_model``), so the process only reads the
week's date and points Terria at that layer: nothing is drawn per request, and the layer is always the newest forecast.
``runs_catalog`` lists every kept run by its own dates, for the catalog's runs folder, each headed by its observed
week 1 once there is one.
"""
import datetime
import json
import logging
import pathlib
import zoneinfo
from typing import Any, Dict, Iterable, List, Tuple, Union

import pandas as pd
import xarray as xr

from eddie_antarctica.sea_ice.inputs.land_mask_from_nsidc import is_not_sea
from eddie_antarctica.sea_ice.model import sic_data_from_nc, sic_to_nc
from eddie_antarctica.sea_ice.model.sic_data_from_nc import TIME_COLUMN, VALUE_COLUMN, point_series
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod

log = logging.getLogger(__name__)

# The SLD every week's layer is drawn with, already in ``src/static/geo``.
STYLE = "sic_forecast_8w"

# The same colours for the whole-percent layers kept for every run (``runs_catalog``).
PERCENT_STYLE = "sic_forecast_8w_percent"
# Style of each run's forecast-minus-observed week 1, ``src/static/geo/sic_forecast_diff.sld``.
DIFF_STYLE = "sic_forecast_diff"

# What a run's extra layers show in Terria, filled in per run by ``runs_catalog``.
OBSERVED_DESCRIPTION = ("What the NSIDC satellites measured in the week ending {week1_long}: the average of its 7 "
                        "daily sea ice concentrations on NSIDC's own 25 km grid, exactly as measured, coloured like "
                        "the forecast to compare with this run's week 1.{downloaded}")
DIFF_DESCRIPTION = ("This run's forecast for the week ending {week1_long} minus what was observed, on the model's 1° "
                    "cells (NSIDC regridded as the model sees it), in percentage points: blue where the forecast had "
                    "too much ice, red where it had too little, clear within 5 points. {run_note}.{downloaded}")
CELLS_DESCRIPTION = ("This run's week 1 exactly as the model output it, on its 1° cells with only land cut out: the "
                     "forecast the difference subtracts from. {run_note}.")

# Every run's dated layers (``runs_catalog``) and each week's newest forecast (``timeline``) stacked into one layer with
# a time dimension (``serve_model.add_runs_mosaic_to_geoserver``), in a workspace of their own so the core doesn't
# list them under Terria's Static Files.
RUNS_WORKSPACE = "sea_ice_runs"
RUNS_MOSAIC = "sic_forecast_timeline"

# Week 1 of the newest forecast as one polygon per model cell, a PostGIS table and its layer in Static Files
# (``serve_model.add_cells_polygons_to_geoserver``), to compare with the raw raster.
POLYGONS_LAYER = "sic_forecast_week1_polygons"

# A new run is due every Monday, so a newest run older than this means the weekly forecast has stopped.
STALE_AFTER = datetime.timedelta(days=8)

# Chart route in ``eddie_antarctica/blueprint.py``; Terria appends the GetFeatureInfo query to it.
TIMESERIES_ROUTE = "/sea-ice-forecast-timeseries"

# Form label -> GeoServer ``interpolations`` value; the first entry is the form default. The map is always
# resampled, and nearest neighbour is the closest to the raw cells. Values must stay exact GeoServer values:
# any other string throws in GeoServer instead of drawing.
DISPLAY_LABELS = {"Raw 1° cells": "nearest neighbor", "Smoothed": "bilinear"}

# GeoServer ``interpolations`` from a click -> how the chart reads the forecast; anything else is the route's 400.
CHART_METHODS = {"nearest neighbor": ChartMethod.NEAREST, "bilinear": ChartMethod.LINEAR}


def layer_name(week: int, raw: bool = False) -> str:
    """
    Name the GeoServer layer for one forecast week.

    Parameters
    ----------
    week : int
        Forecast week, 1-based.
    raw : bool
       True for the week's raw layer, the model output as it is; False for the layer drawn smoothed.

    Returns
    -------
    str
        ``sic_forecast_week<week>``, or ``sic_forecast_week<week>_raw``.
    """
    return f"sic_forecast_week{week}{'_raw' if raw else ''}"


def forecast_run(forecast: pathlib.Path) -> Tuple[int, str]:
    """
    Read a forecast run's length and week 1 date from its file name, without opening it.

    Parameters
    ----------
    forecast : pathlib.Path
        A ``sic_forecast_<weeks>w_<YYYY-MM-DD of week 1>.nc``, as ``sic_to_nc.forecast_to_nc`` names it.

    Returns
    -------
    Tuple[int, str]
        The number of weeks, and week 1's date, ``YYYY-MM-DD``.
    """
    _, weeks, week1 = forecast.stem.rsplit("_", 2)
    return int(weeks[:-1]), week1


def timeline(forecasts: Iterable[pathlib.Path]) -> List[Tuple[datetime.date, pathlib.Path, int]]:
    """
    Pick, for each forecast week on the timeline, the newest run that covers it, without opening the runs.

    A run covers the weeks from its own week 1 up to the next run's week 1, and the newest run all of its weeks. So a
    week a run was missed for comes from the run before, and runs whose dates don't line up never overlap.

    Parameters
    ----------
    forecasts : Iterable[pathlib.Path]
        Forecast runs, ``sic_forecast_<weeks>w_<YYYY-MM-DD of week 1>.nc``, in any order.

    Returns
    -------
    List[Tuple[datetime.date, pathlib.Path, int]]
        Oldest first: each week's date, the run it comes from, and its index into that run's ``time``.
    """
    runs = sorted((datetime.date.fromisoformat(week1), n_weeks, forecast)
                  for forecast in forecasts for n_weeks, week1 in [forecast_run(forecast)])
    weeks = []
    for (week1, n_weeks, forecast), (next_week1, _, _) in zip(runs, runs[1:] + [(datetime.date.max, 0, None)]):
        weeks += [(week1 + datetime.timedelta(weeks=week), forecast, week) for week in range(n_weeks)
                  if week1 + datetime.timedelta(weeks=week) < next_week1]
    return weeks


def timeline_series(longitude: float, latitude: float, directory: pathlib.Path, method: ChartMethod,
                    nsidc_path: Union[pathlib.Path, None] = None) -> pd.DataFrame:
    """
    Chart the timeline at a point: each week as the newest run covering it forecast it (``timeline``).

    Parameters
    ----------
    longitude : float
        Clicked longitude in degrees.
    latitude : float
        Clicked latitude in degrees.
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    method : ChartMethod
        As for ``sic_data_from_nc.point_series``.
    nsidc_path : Union[pathlib.Path, None]
        As for ``sic_data_from_nc.point_series``.

    Returns
    -------
    pandas.DataFrame
        ``sic_data_from_nc.point_series``'s columns, one row per week on the timeline it has a value for. A run that
        can't be read is logged and left out.
    """
    empty = pd.DataFrame(columns=[TIME_COLUMN, VALUE_COLUMN])
    # Once, not once per run: is_not_sea reads the whole NSIDC-0780 mask.
    if method == ChartMethod.LINEAR and nsidc_path is not None and is_not_sea(nsidc_path, longitude, latitude):
        return empty
    weeks = timeline(directory.glob(sic_data_from_nc.FORECAST_GLOB))
    series = {}
    for forecast in dict.fromkeys(forecast for _, forecast, _ in weeks):
        try:
            series[forecast] = point_series(longitude, latitude, forecast, method)
        except (OSError, KeyError, ValueError):
            log.warning("Sea ice forecast run %s left out of the timeline chart", forecast, exc_info=True)
    rows = [series[forecast].iloc[week:week + 1] for _, forecast, week in weeks if forecast in series]
    return pd.concat(rows, ignore_index=True) if rows else empty


def run_layer_name(week: int, week1: str) -> str:
    """
    Name the GeoServer layer for one week of a past or present forecast run, which keeps it however many runs follow.

    Parameters
    ----------
    week : int
        Forecast week, 1-based.
    week1 : str
        The run's week 1 date, ``YYYY-MM-DD``.

    Returns
    -------
    str
        ``sic_forecast_week<week>_<week1>``: the week's smoothed layer.
    """
    return f"{layer_name(week)}_{week1}"


def observed_layer_name(last_day: str) -> str:
    """
    Name the GeoServer layer for a forecast run's week 1 as it was observed.

    Parameters
    ----------
    last_day : str
        The run's week 1 date, ``YYYY-MM-DD``: the last of the week's seven days.

    Returns
    -------
    str
        ``sic_observed_<last_day>``: the mean of the week's seven observed days, drawn like a smoothed forecast week.
    """
    return f"sic_observed_{last_day}"


def diff_layer_name(last_day: str) -> str:
    """
    Name the GeoServer layer for a forecast run's week 1 minus what was observed that week.

    Parameters
    ----------
    last_day : str
        The run's week 1 date, ``YYYY-MM-DD``: the last of the week's seven days.

    Returns
    -------
    str
        ``sic_diff_<last_day>``: percentage points, negative where the forecast had too little ice.
    """
    return f"sic_diff_{last_day}"


def cells_layer_name(last_day: str) -> str:
    """
    Name the GeoServer layer for a forecast run's week 1 on the model's own 1° cells, the forecast its diff subtracts.

    Parameters
    ----------
    last_day : str
        The run's week 1 date, ``YYYY-MM-DD``: the last of the week's seven days.

    Returns
    -------
    str
        ``sic_cells_<last_day>``: whole percents, untouched model output with only land cut out.
    """
    return f"sic_cells_{last_day}"


def nz_time(path: pathlib.Path) -> datetime.datetime:
    """
    Read when a file was written, in New Zealand time.

    Parameters
    ----------
    path : pathlib.Path
        The file.

    Returns
    -------
    datetime.datetime
        The file's modification time, in ``Pacific/Auckland``.
    """
    return datetime.datetime.fromtimestamp(path.stat().st_mtime, zoneinfo.ZoneInfo("Pacific/Auckland"))


def observed_layers(week1: str, run_note: str, published: List[str],
                    inputs_dir: pathlib.Path) -> List[Tuple[str, str, str, str]]:
    """
    List the layers that compare a run's week 1 with what was observed, once that week has been observed.

    Parameters
    ----------
    week1 : str
        The run's week 1 date, ``YYYY-MM-DD``.
    run_note : str
        When the run was made, as ``runs_catalog`` words it.
    published : List[str]
        The layer names GeoServer holds.
    inputs_dir : pathlib.Path
        Where the inputs task keeps the raw NSIDC files, to say when the observed week was downloaded.

    Returns
    -------
    List[Tuple[str, str, str, str]]
        ``(name, GeoServer layer, style, description)`` for Observed, Forecast minus observed and, if published, the
        1° cells; empty before week 1 is observed.
    """
    if diff_layer_name(week1) not in published:
        return []
    week1_date = datetime.date.fromisoformat(week1)
    week1_short = f"{week1_date:%d/%m/%y}"
    # Week 1's first raw NSIDC file; when it was written is when the observed week was downloaded.
    nsidc_file = min(inputs_dir.glob(f"raw/nsidc/sic_pss25_{week1_date:%Y%m%d}_*.nc"), default=None)
    downloaded = f" Observed data downloaded on {nz_time(nsidc_file):%d/%m/%Y at %I:%M:%S %p}." if nsidc_file else ""
    fill = {"week1_long": f"{week1_date:%d/%m/%Y}", "run_note": run_note, "downloaded": downloaded}
    layers = [(f"Observed ({week1_short})", observed_layer_name(week1), PERCENT_STYLE,
               OBSERVED_DESCRIPTION.format(**fill)),
              (f"Forecast minus observed ({week1_short})", diff_layer_name(week1), DIFF_STYLE,
               DIFF_DESCRIPTION.format(**fill))]
    if cells_layer_name(week1) in published:
        layers.append((f"Forecast on 1° cells ({week1_short})", cells_layer_name(week1), PERCENT_STYLE,
                       CELLS_DESCRIPTION.format(**fill)))
    return layers


def runs_catalog(directory: pathlib.Path, geoserver_url: str, published: List[str],
                 inputs_dir: pathlib.Path, backend_url: str) -> Dict[str, Any]:
    """
    List every published forecast run for Terria, newest first.

    Parameters
    ----------
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    geoserver_url : str
        Public GeoServer root, e.g. ``http://localhost:8088``.
    published : List[str]
        The layer names GeoServer holds; a run is listed once its last week is published.
    inputs_dir : pathlib.Path
        Where the inputs task keeps the raw NSIDC files, to say when the observed week was downloaded.
    backend_url : str
        Public backend root, e.g. ``http://localhost:5000``.

    Returns
    -------
    Dict[str, Any]
        ``{"catalog": [...]}``, one Terria group per run. When the newest run's week 1 falls more than
        ``STALE_AFTER`` ago, its group says the weekly forecast has stopped.
    """
    runs = []
    forecasts = directory.glob(sic_data_from_nc.FORECAST_GLOB)
    for forecast in sorted(forecasts, key=lambda f: forecast_run(f)[1], reverse=True):
        n_weeks, week1 = forecast_run(forecast)
        if run_layer_name(n_weeks, week1) not in published:
            continue
        dates = pd.date_range(week1, periods=n_weeks, freq=sic_to_nc.FORECAST_STEP)
        run_time = nz_time(forecast)
        # No closing full stop: the descriptions add their own.
        run_note = f"This forecast was run on {run_time:%d/%m/%Y at %I:%M:%S %p}"
        weeks = [run_layer_name(week, week1) for week in range(1, n_weeks + 1)]
        # (name, GeoServer layer, style, description), in the order Terria lists them.
        layers = observed_layers(week1, run_note, published, inputs_dir) + [
            (f"Sea Ice Forecast on {date:%d/%m/%y} (run {run_time:%d/%m/%y %I:%M %p})", layer, PERCENT_STYLE, run_note)
            for layer, date in zip(weeks, dates)]
        chart = {"supportsGetTimeseries": True, "getFeatureInfoUrl": f"{backend_url}{TIMESERIES_ROUTE}",
                 "getFeatureInfoParameters": {"interpolations": "bilinear", "run": week1}}
        members = [{
            "type": "wms",
            "name": name,
            "description": description,
            "url": f"{geoserver_url}/geoserver/{RUNS_WORKSPACE}/{layer}/wms",
            "layers": layer,
            "styles": style,
            "crs": "EPSG:4326",
            **(chart if layer in weeks else {}),
        } for name, layer, style, description in layers]
        group, about = f"Forecast from {dates[0]:%d/%m/%y}", run_note
        # Week 1, not the file time: a run rewritten from stalled inputs keeps its old week 1 but a new file time.
        if not runs and pd.Timestamp.now().normalize() - dates[0] > STALE_AFTER:
            group += " (out of date)"
            about = (f"<strong>This is the newest forecast, and it is out of date.</strong> Its week 1 ends "
                     f"{dates[0]:%d/%m/%Y}. A new run with new data is due every Monday, so the weekly forecast has "
                     f"stopped. {run_note}")
        runs.append({"type": "group", "name": group, "description": about, "members": members})
    return {"catalog": runs}


def week_date(forecast: Union[str, pathlib.Path], week: int) -> str:
    """
    Read one forecast week's date, for the layer's title.

    Parameters
    ----------
    forecast : Union[str, pathlib.Path]
        A forecast NetCDF with a ``time`` coordinate, one step per week.
    week : int
        Forecast week, 1-based.

    Returns
    -------
    str
        The week's date, ``YYYY-MM-DD``.
    """
    with xr.open_dataset(forecast) as dataset:
        return pd.Timestamp(dataset["time"].values[week - 1]).strftime("%Y-%m-%d")


def catalog_item(week: int, date: str, geoserver_url: str, backend_url: str,
                 interpolation: str = "nearest neighbor") -> str:
    """
    Build the Terria catalog member JSON for one published forecast week.

    Parameters
    ----------
    week : int
        Forecast week, 1-based.
    date : str
        The week's date from the forecast's ``time``, ``YYYY-MM-DD``.
    geoserver_url : str
        Public GeoServer root, e.g. ``http://localhost:8088``.
    backend_url : str
        Public backend root, e.g. ``http://localhost:5000``.
    interpolation : str
        A ``DISPLAY_LABELS`` value: which week layer to draw, raw or smoothed. Terria sends it with every
        click, so the chart reads the forecast the way the map draws it. Defaults to the raw cells.

    Returns
    -------
    str
        A WMS catalog member, in format ``application/vnd.terriajs.catalog-member+json``.
    """
    return json.dumps({
        "type": "wms",
        "name": f"Sea ice concentration -- week {week} ({date})",
        "url": f"{geoserver_url}/geoserver/static_files/wms",
        "layers": layer_name(week, raw=CHART_METHODS[interpolation] == ChartMethod.NEAREST),
        "styles": STYLE,
        "crs": "EPSG:4326",
        "supportsGetTimeseries": True,
        "getFeatureInfoUrl": f"{backend_url}{TIMESERIES_ROUTE}",
        "getFeatureInfoParameters": {"interpolations": interpolation},
    })
