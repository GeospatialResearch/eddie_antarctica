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
Store every forecast run's values per 1° cell in PostGIS, for SQL queries across runs.

One row per run and cell holds the cell's weeks as arrays, as the Water Tracing Dashboard keeps one row per cell with
its timestamps and values. Values are whole percents, the 8-bit values the run layers keep. The map and the charts
still read the forecast NetCDF files; this table is a copy of them, rewritten whenever a run's file is.
"""
import datetime
import logging
import pathlib
from typing import Any, Dict, List

import numpy as np
import pandas as pd
import xarray as xr
from geoalchemy2 import Geometry
from sqlalchemy import Column, Date, DateTime, SmallInteger, delete, insert, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import Engine

from eddie.digitaltwin import tables
from eddie_antarctica.sea_ice.model import sic_data_from_nc, sic_to_nc
from eddie_antarctica.sea_ice.sea_ice_forecast_layer import forecast_run

log = logging.getLogger(__name__)


class SeaIceForecastCells(tables.Base):  # pylint: disable=too-few-public-methods
    """
    The ``sea_ice_forecast_cells`` table: one row per forecast run and 1° model cell.

    Attributes
    ----------
    run_week1 : datetime.date
        The run's week 1 date, which names its forecast file.
    lat : int
        The cell's latitude as the forecast file labels it.
    lon : int
        The cell's longitude as the forecast file labels it, -180..179.
    geometry : Point
        The same position, EPSG:4326.
    valid_dates : List[datetime.date]
        The date each forecast week is valid on, week 1 first.
    sic : List[Optional[int]]
        Sea ice concentration for each of ``valid_dates``, whole percent 0..100 rounded down; null where the model has
        no value (an NSIDC flag).
    written_at : datetime.datetime
        When the run's forecast file was written: a newer file, from a rerun of the week, replaces the rows.
    """

    __tablename__ = "sea_ice_forecast_cells"
    run_week1 = Column(Date, primary_key=True)
    lat = Column(SmallInteger, primary_key=True)
    lon = Column(SmallInteger, primary_key=True)
    geometry = Column(Geometry("POINT", srid=4326))
    valid_dates = Column(ARRAY(Date))
    sic = Column(ARRAY(SmallInteger))
    written_at = Column(DateTime(timezone=True))


def written_at(forecast: pathlib.Path) -> datetime.datetime:
    """
    Say when a forecast file was written, as the table stores it.

    Parameters
    ----------
    forecast : pathlib.Path
        A forecast NetCDF.

    Returns
    -------
    datetime.datetime
        Its modification time, UTC.
    """
    return datetime.datetime.fromtimestamp(forecast.stat().st_mtime, datetime.timezone.utc)


def forecast_rows(forecast: pathlib.Path) -> List[Dict[str, Any]]:
    """
    Read one forecast run as ``SeaIceForecastCells`` rows, leaving out cells with no value in any week.

    Parameters
    ----------
    forecast : pathlib.Path
        A ``sic_forecast_<weeks>w_<week 1>.nc``, as ``sic_to_nc.forecast_to_nc`` writes it.

    Returns
    -------
    List[Dict[str, Any]]
        One row per cell, ready to insert.
    """
    with xr.open_dataset(forecast) as dataset:
        percent = sic_to_nc.whole_percent(dataset[sic_data_from_nc.VARIABLE].load()).transpose("lat", "lon", "time")
    valid_dates = [day.date() for day in pd.DatetimeIndex(percent["time"].values)]
    run = {"run_week1": datetime.date.fromisoformat(forecast_run(forecast)[1]), "valid_dates": valid_dates,
           "written_at": written_at(forecast)}
    values, lats, lons = percent.values, percent["lat"].values.astype(int), percent["lon"].values.astype(int)
    rows = []
    for i, j in np.argwhere(~np.isnan(values).all(axis=2)):
        lat, lon = int(lats[i]), int(lons[j])
        rows.append({**run, "lat": lat, "lon": lon, "geometry": f"SRID=4326;POINT({lon} {lat})",
                     "sic": [None if np.isnan(value) else int(value) for value in values[i, j]]})
    return rows


def add_runs_to_db(directory: pathlib.Path, engine: Engine) -> None:
    """
    Store every forecast run on disk that the table doesn't hold yet, or holds from an older file of the same week.

    A run that can't be read is logged and skipped, so it doesn't hold back the runs after it.

    Parameters
    ----------
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    engine : Engine
        The database, as ``eddie.digitaltwin.setup_environment.get_database`` connects to it.
    """
    with engine.connect() as conn:
        tables.create_table(conn, SeaIceForecastCells)
        stored = set(conn.execute(select(SeaIceForecastCells.run_week1, SeaIceForecastCells.written_at).distinct()))
    for forecast in sorted(directory.glob(sic_data_from_nc.FORECAST_GLOB)):
        try:
            run_week1 = datetime.date.fromisoformat(forecast_run(forecast)[1])
            if (run_week1, written_at(forecast)) in stored:
                continue
            rows = forecast_rows(forecast)
        except (OSError, ValueError):
            log.warning("Sea ice forecast run %s not stored", forecast, exc_info=True)
            continue
        # The core's engine autocommits; one transaction, so a run is never left half stored and then skipped.
        with engine.execution_options(isolation_level="READ COMMITTED").begin() as conn:
            conn.execute(delete(SeaIceForecastCells).where(SeaIceForecastCells.run_week1 == run_week1))
            if rows:
                conn.execute(insert(SeaIceForecastCells), rows)
