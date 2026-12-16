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
"""Tests for the Celery tasks the chart route sends, run in-process."""
import importlib
import io
from pathlib import Path
import sys
import types
from typing import Iterator

import celery
import numpy as np
import pandas as pd
import pytest

from eddie_antarctica.sea_ice.model import sic_to_nc
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod
from tests.test_era5.test_sic_data_from_nsidc import XY, cdr_file
from tests.test_sea_ice.test_model.test_sic_to_nc import INPUT_TIMES, encoded_forecast, model_inputs, node

TASKS = "eddie_antarctica.tasks"
#: Imported by the tasks, bound to the GeoServer stand-in.
SERVE_MODEL = "eddie_antarctica.sea_ice.model.serve_model"
#: Imported by the blueprint, bound to the stand-in config.
PROCESS_SERVICE = "eddie_antarctica.sea_ice.sea_ice_forecast_process_service"


@pytest.fixture(name="tasks")
def fixture_tasks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[types.ModuleType]:
    """
    Import the tasks with the core's Celery app, logging and GeoServer stood in, and its folders in ``tmp_path``.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Installs the stand-ins.
    tmp_path : pathlib.Path
        Holds the forecasts and ``raw/nsidc``.

    Yields
    ------
    types.ModuleType
        ``eddie_antarctica.tasks``, whose tasks run in-process when called.
    """
    monkeypatch.setitem(sys.modules, "eddie.tasks", types.SimpleNamespace(app=celery.Celery(),
                                                                          OnFailureStateTask=celery.Task))
    monkeypatch.setitem(sys.modules, "eddie.digitaltwin.utils", types.SimpleNamespace(setup_logging=lambda: None))
    monkeypatch.setitem(sys.modules, "eddie.geoserver", types.SimpleNamespace())
    # EnvVariable reads every env var as it is imported.
    monkeypatch.setitem(sys.modules, "eddie_antarctica.config", types.SimpleNamespace(EnvVariable=types.SimpleNamespace(
        FORECAST_NETCDF_DIR=tmp_path, SEA_ICE_INPUTS_DIR=tmp_path, SIC_MODEL_DIR=tmp_path,
        FORECAST_NETCDF_LATEST=tmp_path / "none.nc", DATA_DIR=tmp_path)))
    for name in (TASKS, SERVE_MODEL, PROCESS_SERVICE):
        sys.modules.pop(name, None)
    yield importlib.import_module(TASKS)
    for name in (TASKS, SERVE_MODEL, PROCESS_SERVICE):
        sys.modules.pop(name, None)


def test_a_run_charts_its_own_file_beside_what_was_observed(tasks: types.ModuleType, tmp_path: Path) -> None:
    """The run asked for, not the newest; observed only for weeks whose 7 days are all kept, empty after."""
    run = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    sic_to_nc.forecast_to_nc(encoded_forecast() + 0.05, model_inputs().assign_coords(time=INPUT_TIMES + pd.Timedelta(
        weeks=1)), tmp_path)
    (tmp_path / "raw" / "nsidc").mkdir(parents=True)
    for day in pd.date_range(end=run.stem[-10:], periods=7):
        cdr_file(tmp_path / "raw" / "nsidc", f"{day:%Y-%m-%d}", np.full((XY.size, XY.size), 0.3))

    csv = tasks.sea_ice_forecast_point_series(45.0, -42.0, ChartMethod.NEAREST, run=run.stem[-10:])

    chart = pd.read_csv(io.StringIO(csv))
    assert list(chart.columns) == ["Time (UTC)", "Sea ice concentration (fraction)", tasks.OBSERVED_COLUMN]
    assert chart["Time (UTC)"][0].startswith(run.stem[-10:])
    np.testing.assert_allclose(chart["Sea ice concentration (fraction)"], encoded_forecast()[node(45, -42.0)],
                               atol=1e-6)
    assert chart[tasks.OBSERVED_COLUMN][0] == pytest.approx(0.3)
    assert chart[tasks.OBSERVED_COLUMN][1:].isna().all()


def test_a_run_with_no_file_charts_nothing(tasks: types.ModuleType) -> None:
    """A run deleted since its layers were listed is just the header, as off the grid."""
    csv = tasks.sea_ice_forecast_point_series(45.0, -42.0, ChartMethod.NEAREST, run="2024-01-01")

    assert csv.splitlines() == [f"Time (UTC),Sea ice concentration (fraction),{tasks.OBSERVED_COLUMN}"]
