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
Tests for writing the sea ice forecast and its inputs as CF NetCDF, and the map GeoTIFF.

The model inputs are built on the model's native grid -- latitude ascending, longitude
0..359, cell centres -- and every forecast value encodes its own node and week, so a
mirrored, shifted or wrapped grid produces an obviously wrong number. Values are read back
through the app's own NetCDF reader, the code that serves the chart.
"""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import rasterio as rio
import shapely
import xarray as xr

from eddie_antarctica.sea_ice.inputs import land_mask_from_nsidc
from eddie_antarctica.sea_ice.model import sic_data_from_nc, sic_to_nc
from eddie_antarctica.sea_ice.sea_ice_enum import ChartMethod

LATITUDES = np.array([-43.0, -42.0, -41.0])     # ascending, as the model holds them
LONGITUDES = np.arange(360, dtype="float64")    # 0..359
INPUT_TIMES = pd.date_range("2023-12-04", periods=4, freq="7D")
N_WEEKS = 8


def model_inputs() -> xr.Dataset:
    """
    Build the past-four-weeks dataset the model is run on.

    Returns
    -------
    xarray.Dataset
        Coordinates only: ``time``, ``lat`` and ``lon`` on the model's native grid.
    """
    return xr.Dataset(coords={"time": INPUT_TIMES, "lat": LATITUDES, "lon": LONGITUDES})


def encoded_forecast() -> np.ndarray:
    """
    Build a ``(node, week)`` forecast whose every value encodes its own position.

    Returns
    -------
    numpy.ndarray
        ``week * 0.1 + node * 1e-4``, all within 0..1 so none are masked as flags.
    """
    nodes = np.arange(LATITUDES.size * LONGITUDES.size)
    return np.arange(N_WEEKS)[None, :] * 0.1 + nodes[:, None] * 1e-4


def node(longitude: float, latitude: float) -> int:
    """
    Find the model node holding a 0..359 longitude and a latitude.

    Parameters
    ----------
    longitude : float
        Cell-centre longitude in the model's 0..359 convention.
    latitude : float
        Cell-centre latitude.

    Returns
    -------
    int
        Row of the ``(node, week)`` forecast for that cell.
    """
    return int(np.flatnonzero(LATITUDES == latitude)[0]) * LONGITUDES.size + int(longitude)


def test_forecast_weeks_follow_on_from_the_last_input_week(tmp_path: Path) -> None:
    """Week 1 is valid one week after the last input; the file is named for week 1."""
    path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)

    assert path.name == "sic_forecast_8w_2024-01-01.nc"
    with xr.open_dataset(path) as dataset:
        expected = pd.date_range("2024-01-01", periods=N_WEEKS, freq="7D")
        assert (pd.DatetimeIndex(dataset["time"].values) == expected).all()


def test_chart_returns_the_model_values_for_the_clicked_cell(tmp_path: Path) -> None:
    """Clicks in either longitude convention read the node the model wrote there."""
    path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)

    for click, model_cell in (((10.0, -41.0), (10, -41.0)),
                              ((-10.0, -43.0), (350, -43.0)),
                              ((350.0, -43.0), (350, -43.0)),
                              ((-180.0, -42.0), (180, -42.0))):
        series = sic_data_from_nc.point_series(*click, path)
        expected = encoded_forecast()[node(*model_cell)].astype("float32")
        np.testing.assert_array_equal(series.iloc[:, 1].to_numpy(), expected, err_msg=str(click))
    # Between centres the chart blends as the map draws it, across 180 degrees too: 179.8 is 0.8 of the way to 180.
    blend = 0.2 * encoded_forecast()[node(179, -42.0)] + 0.8 * encoded_forecast()[node(180, -42.0)]
    np.testing.assert_allclose(sic_data_from_nc.point_series(179.8, -42.0, path).iloc[:, 1], blend, rtol=1e-6)
    # Raw, 179.8 is inside the 180 cell, which straddles 180 degrees.
    raw = sic_data_from_nc.point_series(179.8, -42.0, path, ChartMethod.NEAREST)
    np.testing.assert_array_equal(raw.iloc[:, 1].to_numpy(),
                                  encoded_forecast()[node(180, -42.0)].astype("float32"))


def test_land_and_pole_hole_flags_become_missing(tmp_path: Path) -> None:
    """Values above 1 are NSIDC flags, not concentrations."""
    forecast = encoded_forecast()
    forecast[node(10, -41.0)] = 254
    path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)

    assert sic_data_from_nc.point_series(10.0, -41.0, path).iloc[:, 1].isna().all()


def test_geotiff_is_the_last_week_with_the_antimeridian_column_repeated(tmp_path: Path) -> None:
    """The map shows week 8, in EPSG:4326, with no gap between 179.5 and 180."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    tif_path = sic_to_nc.nc_to_gtiff(nc_path, tmp_path / "sic_forecast_8w.tif")

    week8 = encoded_forecast()[:, -1].astype("float32")
    with rio.open(tif_path) as raster:
        assert raster.crs.to_epsg() == 4326
        assert (raster.width, raster.height) == (362, 3)
        assert np.isnan(raster.nodata)                   # flags and land render transparent
        pixels = [value[0] for value in raster.sample([(10.0, -41.0), (-180.0, -42.0), (179.8, -42.0)])]
    assert pixels == [week8[node(10, -41.0)], week8[node(180, -42.0)], week8[node(180, -42.0)]]


def test_geotiff_has_a_cell_on_both_sides_of_the_antimeridian(tmp_path: Path) -> None:
    """Bilinear blends each pixel with its neighbours, so a missing neighbour west of -180 draws a seam at 180."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    tif_path = sic_to_nc.nc_to_gtiff(nc_path, tmp_path / "sic_forecast_8w.tif")

    week8 = encoded_forecast()[:, -1].astype("float32")
    with rio.open(tif_path) as raster:
        assert (raster.bounds.left, raster.bounds.right) == (-181.5, 180.5)
        pixels = [value[0] for value in raster.sample([(-180.8, -42.0), (180.2, -42.0)])]
    assert pixels == [week8[node(179, -42.0)], week8[node(180, -42.0)]]


def test_inputs_in_either_longitude_convention_write_the_same_grid(tmp_path: Path) -> None:
    """A preprocessed dataset on 0..359 or -180..179 is stored identically."""
    values = np.random.default_rng(0).uniform(0, 1, (LATITUDES.size, LONGITUDES.size)).astype("float32")
    native = xr.Dataset({"sic": (("lat", "lon"), values)}, coords={"lat": LATITUDES, "lon": LONGITUDES})
    wrapped = native.assign_coords(lon=((native.lon + 180) % 360) - 180)

    with xr.open_dataset(sic_to_nc.to_cf_netcdf(native, tmp_path / "a.nc"), decode_coords="all") as first, \
            xr.open_dataset(sic_to_nc.to_cf_netcdf(wrapped, tmp_path / "b.nc"), decode_coords="all") as second:
        xr.testing.assert_identical(first, second)
        assert first.attrs["Conventions"] == "CF-1.8"
        assert first.rio.crs.to_epsg() == 4326
        assert float(first.lat[0]) > float(first.lat[-1])                 # north first
        assert (float(first.lon[0]), float(first.lon[-1])) == (-180.0, 179.0)


def test_geotiff_can_be_any_week(tmp_path: Path) -> None:
    """The WPS process asks for one week by its 0-based index into ``time``."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    tif_path = sic_to_nc.nc_to_gtiff(nc_path, tmp_path / "week3.tif", week=2)

    week3 = encoded_forecast()[:, 2].astype("float32")
    with rio.open(tif_path) as raster:
        assert next(raster.sample([(10.0, -41.0)]))[0] == week3[node(10, -41.0)]


def test_geotiff_from_a_native_order_file_is_north_up_on_minus_180_to_180(tmp_path: Path) -> None:
    """A file kept in the model's own order (lat ascending, lon 0..359) still maps onto EPSG:4326 bounds."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    with xr.open_dataset(nc_path, decode_coords="all") as dataset:
        native = dataset.assign_coords(lon=dataset.lon % 360).sortby("lon").sortby("lat").load()
    native.to_netcdf(tmp_path / "native.nc")
    tif_path = sic_to_nc.nc_to_gtiff(tmp_path / "native.nc", tmp_path / "native.tif")

    week8 = encoded_forecast()[:, -1].astype("float32")
    with rio.open(tif_path) as raster:
        assert raster.transform.e < 0                                      # north up
        assert raster.bounds.left == -181.5                                 # the -180 column, centred on its label
        pixels = [value[0] for value in raster.sample([(10.0, -41.0), (-10.0, -43.0)])]
    assert pixels == [week8[node(10, -41.0)], week8[node(350, -43.0)]]


def test_cells_as_polygons_are_the_raw_geotiff_pixels_with_open_water_and_flags_left_out(tmp_path: Path) -> None:
    """One box per drawn cell of the week, each exactly the raw layer's pixel for that cell, on -180..180."""
    forecast = encoded_forecast()
    forecast[node(10, -41.0)] = 254                                   # a flag, NaN in the file
    nc_path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)

    cells = sic_to_nc.cells_polygons(nc_path, 0)

    week1 = forecast[:, 0].astype("float32")                          # under 0.01 along the first 100 of -43
    week1[node(10, -41.0)] = np.nan
    assert cells.crs.to_epsg() == 4326
    assert len(cells) == np.count_nonzero(week1 >= 0.01) == week1.size - 101
    assert not cells.contains(shapely.Point(10.0, -41.0)).any()
    assert not cells.contains(shapely.Point(10.0, -43.0)).any()
    assert cells["sic"].min() >= 0.01
    assert cells.total_bounds.tolist() == [-180.5, -43.5, 179.5, -40.5]
    with rio.open(sic_to_nc.nc_to_gtiff(nc_path, tmp_path / "raw.tif", 0)) as raster:
        for longitude, model_longitude, latitude in ((30.0, 30, -42.0), (-180.0, 180, -43.0), (179.0, 179, -41.0)):
            row, col = raster.index(longitude, latitude)
            left, top = raster.xy(row, col, offset="ul")
            right, bottom = raster.xy(row, col, offset="lr")
            cell = cells[cells.contains(shapely.Point(longitude, latitude))]
            assert len(cell) == 1
            assert cell.total_bounds.tolist() == [left, bottom, right, top]
            assert cell["sic"].iloc[0] == week1[node(model_longitude, latitude)]


#: NSIDC-0780 class names, with values of the test's own choosing.
NSIDC_CLASSES = {"ocean_no_region_specified": 0, "ross_sea": 4, "land": 30, "fresh_free_water": 32, "ice_on_land": 33,
                 "floating_ice_shelf": 34, "ocean_disconnected": 35}


def nsidc_mask(path: Path, step: float, land: np.ndarray, south: float = -42.5, north: float = -40.5) -> Path:
    """
    Write an NSIDC-0780-shaped file on a lat/lon grid that is all sea except for some boxes of land.

    Parameters
    ----------
    path : Path
        Where to write the file.
    step : float
        Resolution of the grid in degrees, its cells centred on multiples of ``step`` in longitude.
    land : numpy.ndarray
        Rows of ``(west, east, south, north)`` in 0..360 longitudes: cells centred inside a box are land.
    south : float
        Southern edge of the grid; south of it is off the grid, so sea.
    north : float
        Northern edge of the grid.

    Returns
    -------
    Path
        The written file.
    """
    x = np.arange(-180, 180, step)
    y = np.arange(north - step / 2, south, -step)
    surface = np.zeros((y.size, x.size), dtype="uint8")
    for west, east, box_south, box_north in land:
        in_box = (((x % 360) >= west) & ((x % 360) <= east))[None, :] & ((y >= box_south) & (y <= box_north))[:, None]
        surface[in_box] = NSIDC_CLASSES["land"]
    regions = xr.DataArray(surface, dims=("y", "x"), coords={"x": x, "y": y},
                           name=land_mask_from_nsidc.MASK_VARIABLE,
                           attrs={"flag_values": np.array(list(NSIDC_CLASSES.values()), dtype="uint8"),
                                  "flag_meanings": " ".join(NSIDC_CLASSES)})
    regions.rio.write_crs("EPSG:4326").to_dataset().to_netcdf(path)
    return path


def test_display_geotiff_is_cut_along_a_coast_finer_than_the_model_grid(tmp_path: Path) -> None:
    """The fine grid is cut where the mask is land: a half-land model cell is half drawn, and unmasked rows are sea."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    mask_path = nsidc_mask(tmp_path / "nsidc.nc", 0.25,
                           np.array([(9.5, 10.5, -42.5, -41.5), (20.25, 20.5, -42.5, -41.5)]))

    tif_path = sic_to_nc.display_gtiff(nc_path, tmp_path / "display.tif", 7, mask_path)

    week8 = encoded_forecast()[:, -1].astype("float32")
    with rio.open(tif_path) as raster:
        assert raster.crs.to_epsg() == 4326
        assert (raster.count, raster.dtypes[0], raster.compression.name) == (1, "float32", "lzw")
        assert np.isnan(raster.nodata)
        assert (raster.width, raster.height) == (7200, 60)
        np.testing.assert_allclose(raster.bounds, (-180.0, -43.5, 180.0, -40.5))
        np.testing.assert_allclose(raster.res, sic_to_nc.DISPLAY_RESOLUTION)
        points = [(30.025, -41.025), (10.025, -43.025), (10.0, -42.0), (19.8, -42.0), (20.3, -42.0)]
        sea, south_of_the_mask, land, half_sea, half_land = (value[0] for value in raster.sample(points))
    assert sea == pytest.approx(week8[node(30, -41.0)], abs=2e-3)
    assert south_of_the_mask == pytest.approx(week8[node(10, -43.0)], abs=2e-3)
    assert not np.isnan(half_sea)
    assert np.isnan([land, half_land]).all()


def test_a_model_cell_that_is_mostly_land_is_left_out_of_the_blend(tmp_path: Path) -> None:
    """A fine mask is averaged over the model cell: a strip of sea through a mostly-land cell draws its sea neighbours."""
    forecast = np.full_like(encoded_forecast(), 0.2)
    forecast[node(10, -42.0)] = 0.9
    nc_path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)
    mask_path = nsidc_mask(tmp_path / "nsidc.nc", 0.25,
                           np.array([(9.5, 9.9, -42.5, -41.5), (10.1, 10.5, -42.5, -41.5)]))

    tif_path = sic_to_nc.display_gtiff(nc_path, tmp_path / "display.tif", 0, mask_path)

    with rio.open(tif_path) as raster:
        strip_of_sea = next(raster.sample([(10.025, -42.025)]))[0]
        assert np.nanmax(raster.read(1)) <= np.float32(0.2) + 1e-6
    assert strip_of_sea == pytest.approx(0.2)


def test_smooth_display_geotiff_blends_sea_cells_only(tmp_path: Path) -> None:
    """A high value the model gives a land cell never reaches the sea around it, and 180 degrees shows no seam."""
    forecast = np.full_like(encoded_forecast(), 0.2)
    forecast[node(179, -41.0)] = 0.1
    forecast[node(10, -42.0)] = 0.9
    nc_path = sic_to_nc.forecast_to_nc(forecast, model_inputs(), tmp_path)
    mask_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -42.0, -42.0)]))

    tif_path = sic_to_nc.display_gtiff(nc_path, tmp_path / "smooth.tif", 0, mask_path)

    with rio.open(tif_path) as raster:
        pixels = raster.read(1)
        land, beside_land, west_of_180, east_of_180 = (value[0] for value in raster.sample(
            [(10.0, -42.0), (10.8, -42.0), (179.99, -41.0), (-179.99, -41.0)]))
    assert np.isnan(land)
    assert beside_land == pytest.approx(0.2)
    assert np.nanmax(pixels) <= np.float32(0.2) + 1e-6
    assert np.isnan(pixels).sum() < 21 * 21
    assert west_of_180 == pytest.approx(0.1975, abs=1e-4)
    assert east_of_180 == pytest.approx(0.2)


def test_cells_geotiff_keeps_each_model_cell_as_it_is_with_only_land_cut_out(tmp_path: Path) -> None:
    """No blend and no fill: every sea cell keeps its own value, and a land cell is left out, not filled in."""
    nc_path = sic_to_nc.forecast_to_nc(encoded_forecast(), model_inputs(), tmp_path)
    mask_path = nsidc_mask(tmp_path / "nsidc.nc", 1.0, np.array([(10.0, 10.0, -42.0, -42.0)]))

    tif_path = sic_to_nc.cells_gtiff(nc_path, tmp_path / "cells.tif", 0, mask_path)

    week1 = encoded_forecast()[:, 0].astype("float32")
    with rio.open(tif_path) as raster:
        assert raster.res == (1.0, 1.0)
        points = [(10.0, -42.0), (30.3, -42.0), (11.0, -42.0)]
        land, sea, sea_beside_land = (value[0] for value in raster.sample(points))
    assert np.isnan(land)
    assert sea == week1[node(30, -42.0)]
    assert sea_beside_land == week1[node(11, -42.0)]


def test_difference_geotiff_refuses_grids_that_really_differ(tmp_path: Path) -> None:
    """A shifted grid would publish an empty layer that is never redone, so it fails and is retried instead."""
    for name, x in (("forecast", np.arange(4.0)), ("observed", np.arange(4.0) + 0.5)):
        xr.DataArray(np.full((2, 4), 0.5, dtype="float32"), dims=("y", "x"), coords={"y": [-41.0, -42.0], "x": x},
                     ).rio.write_crs(4326).rio.to_raster(tmp_path / f"{name}.tif")
    with pytest.raises(ValueError):
        sic_to_nc.difference_gtiff(tmp_path / "forecast.tif", tmp_path / "observed.tif", tmp_path / "diff.tif")


def test_percent_geotiff_rounds_down_so_no_value_changes_colour_band(tmp_path: Path) -> None:
    """The style's band bounds are whole percents, so rounding down keeps each value in its band; land is 255."""
    # 0.3 and 0.57 are just under themselves in float32, as NSIDC's whole-percent observations are.
    values = np.array([[0.009, 0.149, 0.15, 0.3, 0.57, 0.995, 1.0, np.nan]], dtype="float32")
    grid = xr.DataArray(values, dims=("y", "x"), coords={"y": [-41.0], "x": np.arange(8.0)}).rio.write_crs(4326)
    grid.rio.to_raster(tmp_path / "week.tif")

    with rio.open(sic_to_nc.percent_gtiff(tmp_path / "week.tif")) as raster:
        assert (raster.dtypes[0], raster.nodata) == ("uint8", 255)
        assert raster.read(1).tolist() == [[0, 14, 15, 30, 57, 99, 100, 255]]


def test_difference_geotiff_is_forecast_minus_observed_in_percentage_points(tmp_path: Path) -> None:
    """Negative where the forecast had too little ice, positive where too much; land in either is nodata."""
    # The observed longitudes are a rounding error off the forecast's, as when the two files write them differently.
    for name, values, x in (("forecast", [0.10, 0.75, 0.5, np.nan], np.arange(4.0)),
                            ("observed", [0.40, 0.70, np.nan, 0.5], np.arange(4.0) + 1e-9)):
        grid = xr.DataArray(np.array([values, values], dtype="float32"), dims=("y", "x"),
                            coords={"y": [-41.0, -42.0], "x": x}).rio.write_crs(4326)
        grid.rio.to_raster(tmp_path / f"{name}.tif")

    diff = sic_to_nc.difference_gtiff(tmp_path / "forecast.tif", tmp_path / "observed.tif", tmp_path / "diff.tif")

    with rio.open(diff) as raster:
        assert (raster.dtypes[0], raster.nodata) == ("int16", sic_to_nc.DIFF_NODATA)
        assert raster.read(1).tolist() == [[-30, 5, sic_to_nc.DIFF_NODATA, sic_to_nc.DIFF_NODATA]] * 2
