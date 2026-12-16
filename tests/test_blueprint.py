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
"""Tests for the endpoints the plugin adds to the core Flask app."""
from http.client import BAD_REQUEST, OK
import importlib
import sys
import types
from typing import Dict, List

import flask
import pytest

from tests.test_tasks import fixture_tasks  # noqa: F401  # pylint: disable=unused-import  # the stand-ins

CLICK = {"VERSION": "1.3.0", "CRS": "EPSG:4326", "BBOX": "-90,-180,-40,180", "WIDTH": "360", "HEIGHT": "50",
         "I": "0", "J": "0", "interpolations": "bilinear"}


@pytest.mark.parametrize("query, sent", [({}, (False, None)), ({"timeline": "true"}, (True, None)),
                                         ({"run": "2026-11-17"}, (False, "2026-11-17")), ({"run": "../*"}, BAD_REQUEST)])
def test_the_chart_route_passes_on_only_a_date_as_the_run(tasks: types.ModuleType, monkeypatch: pytest.MonkeyPatch,
                                                          query: Dict[str, str], sent: object) -> None:
    """The run becomes part of a file glob, so anything but YYYY-MM-DD is refused before it reaches the task."""
    monkeypatch.setitem(sys.modules, "eddie.check_celery_alive", types.SimpleNamespace(check_celery_alive=lambda f: f))
    sys.modules.pop("eddie_antarctica.blueprint", None)
    blueprint = importlib.import_module("eddie_antarctica.blueprint")
    calls: List[tuple] = []
    monkeypatch.setattr(tasks.sea_ice_forecast_point_series, "delay",
                        lambda *args: calls.append(args) or types.SimpleNamespace(get=lambda: "csv"))
    app = flask.Flask(__name__)
    app.register_blueprint(blueprint.blueprint)

    response = app.test_client().get("/sea-ice-forecast-timeseries",
                                     query_string={**CLICK, **query})
    sys.modules.pop("eddie_antarctica.blueprint", None)

    if sent == BAD_REQUEST:
        assert response.status_code == BAD_REQUEST and calls == []
    else:
        assert response.status_code == OK and calls == [(-179.5, -40.5, tasks.ChartMethod.LINEAR, *sent)]
