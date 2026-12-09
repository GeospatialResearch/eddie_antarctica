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
"""Tests for the Terria folder of the ERA5 forecast inputs."""
import pathlib

from eddie_antarctica.sea_ice.era5_inputs_layer import LOOKBACK_WEEKS, inputs_catalog
from eddie_antarctica.sea_ice.inputs import sic_data_from_era5

STYLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "src" / "static" / "geo"


def test_inputs_catalog_names_the_folder_with_the_newest_inputs_day(tmp_path: pathlib.Path) -> None:
    """One folder named after the newest inputs, holding a dated folder per week the model reads, newest first."""
    (tmp_path / "sic_inputs_2026-11-29").mkdir()
    (tmp_path / "sic_inputs_2026-12-06").mkdir()

    [group] = inputs_catalog(tmp_path, "http://geo")["catalog"]

    assert group["name"] == "Input layers for this week (06/12/26)"
    assert [week["name"] for week in group["members"]] == [
        "Week ending 06/12/26", "Week ending 29/11/26", "Week ending 22/11/26", "Week ending 15/11/26"]
    assert len(group["members"]) == LOOKBACK_WEEKS
    shorts = [short for short in sic_data_from_era5.ERA5_CDS_RENAME if short != "lsm"]
    for lag, week in enumerate(group["members"], start=1):
        assert [item["layers"] for item in week["members"]] == [f"era5_{short}_lag{lag}" for short in shorts]
    layers = [item for week in group["members"] for item in week["members"]]
    assert {item["url"] for item in layers} == {"http://geo/geoserver/sea_ice_inputs/wms"}
    assert {item["crs"] for item in layers} == {"EPSG:4326"}
    assert all((STYLES_DIR / f"{item['styles']}.sld").exists() for item in layers)
    assert all("doi.org/10.24381/cds.adbb2d47" in item["description"] for item in [group, *layers])


def test_inputs_catalog_has_no_date_before_the_first_inputs(tmp_path: pathlib.Path) -> None:
    """With nothing fetched yet there is no day to show, so the folder keeps its plain name."""
    [group] = inputs_catalog(tmp_path, "http://geo")["catalog"]

    assert group["name"] == "Input layers for this week"
