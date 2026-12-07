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

"""Tests for sic_to_db: each forecast run's values per cell, as the database stores them."""
import datetime
from pathlib import Path

import numpy as np

from eddie_antarctica.sea_ice.model import sic_to_db, sic_to_nc
from tests.test_sea_ice.test_model.test_sic_to_nc import N_WEEKS, encoded_forecast, model_inputs, node


def test_each_cell_is_one_row_of_whole_percents_for_its_run(tmp_path: Path) -> None:
    """One row per run and cell, its 8 weeks as arrays with their dates, like the Water Tracing Dashboard's rows."""
    forecast = encoded_forecast()
    forecast[node(30, -42.0), 2] = 3.0  # an NSIDC flag value, masked to no value
    nc_path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)

    rows = sic_to_db.forecast_rows(nc_path)

    assert len(rows) == 3 * 360
    row = next(row for row in rows if (row["lat"], row["lon"]) == (-42, 30))
    assert row["run_week1"] == datetime.date(2024, 1, 1)
    assert row["valid_dates"] == [datetime.date(2024, 1, 1) + datetime.timedelta(weeks=week) for week in range(N_WEEKS)]
    expected = np.floor(forecast[node(30, -42.0)].astype("float32") * 100 + 1e-3)
    assert row["sic"] == [None if week == 2 else int(value) for week, value in enumerate(expected)]
    assert row["geometry"] == "SRID=4326;POINT(30 -42)"
    assert row["written_at"] == datetime.datetime.fromtimestamp(nc_path.stat().st_mtime, datetime.timezone.utc)


def test_a_cell_with_no_value_in_any_week_is_left_out(tmp_path: Path) -> None:
    """As the Water Tracing Dashboard drops cells that are empty at every time."""
    forecast = encoded_forecast()
    forecast[node(10, -41.0)] = 3.0
    nc_path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)

    assert (-41, 10) not in {(row["lat"], row["lon"]) for row in sic_to_db.forecast_rows(nc_path)}
