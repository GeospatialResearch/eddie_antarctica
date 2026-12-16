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

"""Tests for regridding NSIDC NRT CDR polar-stereographic files onto the model's 1-degree grid."""
from pathlib import Path

import numpy as np
import pytest
import rasterio as rio
import pandas as pd
import xarray as xr

from eddie_antarctica.era5 import MODEL_LAT, MODEL_LON, sic_data_from_nsidc

# A coarse 250 km EPSG:3412 grid over the Southern Ocean, enough to cover the model's band.
XY = np.arange(-5_000_000, 5_000_001, 250_000, dtype="float64")


def cdr_file(directory: Path, day: str, sic: np.ndarray) -> Path:
    """
    Write a minimal NRT CDR daily file, shaped like ``sic_pss25_YYYYMMDD_<platform>_icdr_v04r00.nc``.

    Parameters
    ----------
    directory : pathlib.Path
        Where to write it.
    day : str
        ``YYYY-MM-DD``.
    sic : numpy.ndarray
        ``(y, x)`` concentration, 0..1 with NaN for land / missing.

    Returns
    -------
    pathlib.Path
        The written file.
    """
    path = directory / f"sic_pss25_{day.replace('-', '')}_F17_icdr_v04r00.nc"
    xr.Dataset(
        {"cdr_seaice_conc": (("time", "y", "x"), sic[None].astype("float32")),
         "crs": ((), 0, {"proj4text": "+proj=stere +lat_0=-90 +lat_ts=-70 +lon_0=0 +k=1 +x_0=0 +y_0=0 "
                                      "+a=6378273 +rf=298.279411123064 +units=m +no_defs"})},
        coords={"time": [pd.Timestamp(day) + pd.Timedelta(hours=12)], "y": XY[::-1], "x": XY},
    ).to_netcdf(path)
    return path


def test_uniform_ice_regrids_to_the_same_value_on_the_model_grid(tmp_path: Path) -> None:
    """A uniform field survives the regrid unchanged, on 50 x 360 and dated by day."""
    path = cdr_file(tmp_path, "2025-06-01", np.full((XY.size, XY.size), 0.6))
    sic = sic_data_from_nsidc.build_sic_series([path])
    assert sic.dims == ("time", "lat", "lon")
    np.testing.assert_array_equal(sic.lat, MODEL_LAT)
    np.testing.assert_array_equal(sic.lon, MODEL_LON)
    assert sic.time.values[0] == np.datetime64("2025-06-01")
    np.testing.assert_allclose(sic.values, 0.6, rtol=1e-6)


def test_land_and_missing_cells_count_as_no_ice(tmp_path: Path) -> None:
    """NaN (land / missing) feeds 0 into the regrid instead of being back-filled from nearby ice."""
    path = cdr_file(tmp_path, "2025-06-01", np.full((XY.size, XY.size), np.nan))
    np.testing.assert_array_equal(sic_data_from_nsidc.build_sic_series([path]).values, 0.0)



def test_flag_values_above_one_count_as_no_ice(tmp_path: Path) -> None:
    """Coast / land flags (> 1, e.g. 2.53, 2.54) are no ice, as in the dataprocessor; clipping would make them full ice."""
    path = cdr_file(tmp_path, "2025-06-01", np.full((XY.size, XY.size), 2.54))
    np.testing.assert_array_equal(sic_data_from_nsidc.build_sic_series([path]).values, 0.0)


def test_the_observed_week_is_the_mean_of_its_seven_days_on_their_own_grid(tmp_path: Path) -> None:
    """No regrid: each 25 km cell keeps its own mean; a flag on any day leaves just that day out, a land cell out."""
    for day, value in zip(pd.date_range("2025-06-01", periods=7), np.arange(0.1, 0.75, 0.1)):
        sic = np.full((XY.size, XY.size), value)
        sic[0, 0] = 2.54  # land every day
        sic[0, 1] = 2.53 if day.day == 1 else value  # coast flag on the first day only
        cdr_file(tmp_path, f"{day:%Y-%m-%d}", sic)

    gtiff = sic_data_from_nsidc.observed_week_gtiff(tmp_path, "2025-06-07", tmp_path / "week.tif")

    with rio.open(gtiff) as raster:
        # NSIDC's polar stereographic south. Some GDAL/PROJ versions read it back on WGS 84 (3976) rather than
        # NSIDC's Hughes 1980 ellipsoid (3412); the two differ by about 100 m, under a 25 km pixel.
        assert raster.crs.to_epsg() in (3412, 3976)
        np.testing.assert_allclose(raster.transform.a, 250_000)
        values = raster.read(1)
    assert np.isnan(values[0, 0])
    assert values[0, 1] == pytest.approx(np.mean(np.arange(0.2, 0.75, 0.1)))
    assert values[5, 5] == pytest.approx(0.4)


def test_the_observed_week_waits_while_a_day_is_missing(tmp_path: Path) -> None:
    """Six days of seven are not a week."""
    for day in pd.date_range("2025-06-02", periods=6):
        cdr_file(tmp_path, f"{day:%Y-%m-%d}", np.full((XY.size, XY.size), 0.5))
    assert sic_data_from_nsidc.observed_week_gtiff(tmp_path, "2025-06-07", tmp_path / "week.tif") is None


def test_the_observed_week_at_a_point_is_its_pixels_mean_leaving_flags_out(tmp_path: Path) -> None:
    """A chart reads the 25 km pixel holding the point, as the map draws it; a flagged day is left out, not 0."""
    for day, value in zip(pd.date_range("2025-06-01", periods=7), np.arange(0.1, 0.75, 0.1)):
        sic = np.full((XY.size, XY.size), value)
        sic[20, 20] = 2.53 if day.day == 1 else value  # the pixel at x = y = 0, the pole, flagged on day 1
        sic[4, 4] = 2.54  # the pixel holding 45°W 42°S, land every day
        cdr_file(tmp_path, f"{day:%Y-%m-%d}", sic)

    def at(longitude: float, latitude: float) -> float:
        return sic_data_from_nsidc.observed_week_at(tmp_path, "2025-06-07", longitude, latitude)

    assert at(45.0, -60.0) == pytest.approx(0.4)
    assert at(0.0, -89.9) == pytest.approx(np.mean(np.arange(0.2, 0.75, 0.1)))
    assert np.isnan(at(-45.0, -42.0))  # land all week
    assert np.isnan(at(0.0, -40.0))  # beyond the grid's edge
    assert np.isnan(sic_data_from_nsidc.observed_week_at(tmp_path, "2025-06-08", 45.0, -60.0))  # a day short


def test_files_already_downloaded_are_not_fetched_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rerun reuses the raw files it kept, and only fetches the days it does not have yet."""
    names = ["sic_pss25_20250601_F18_icdr_v04r00.nc", "sic_pss25_20250602_F18_icdr_v04r00.nc"]
    (tmp_path / names[0]).write_bytes(b"kept")
    fetched = []

    def fake_retrieve(url: str, path: Path) -> None:
        fetched.append(url)
        Path(path).write_bytes(b"new")

    monkeypatch.setattr(sic_data_from_nsidc, "_http_listing", lambda url: names)
    monkeypatch.setattr(sic_data_from_nsidc.urllib.request, "urlretrieve", fake_retrieve)

    got = sic_data_from_nsidc.download_nsidc_cdr(pd.Timestamp("2025-06-01"), pd.Timestamp("2025-06-02"), tmp_path)

    assert [url.rsplit("/", 1)[-1] for url in fetched] == [names[1]]
    assert got == [tmp_path / name for name in names]
    assert sorted(p.name for p in tmp_path.iterdir()) == names
