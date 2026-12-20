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
Write the sea ice forecast, and the data it is run on, as CF NetCDF on one EPSG:4326 grid.

Uses ``rio.set_spatial_dims`` + ``rio.write_crs`` + ``to_netcdf``, and a GeoTIFF derived from the
written NetCDF with ``rio.to_raster``, so the map and the chart read one grid.

``to_cf_netcdf`` is the contract for every gridded sea ice file: the forecast written here and
the preprocessed NSIDC/ERA5 inputs alike. ``rioxarray`` comes in with ``geocube``.
"""
import pathlib
from typing import Union

import geopandas as gpd
import numpy as np
import pandas as pd
from rasterio.enums import Resampling
import rioxarray
import shapely
import xarray as xr

from eddie_antarctica.sea_ice.inputs import land_mask_from_nsidc
from eddie_antarctica.sea_ice.model.sic_data_from_nc import VARIABLE
from eddie_antarctica.sea_ice.model.sic_data_from_raster import OPEN_WATER

#: Values above this are NSIDC land/coast/pole-hole flags (251-254), not concentrations.
FLAG_THRESHOLD = 1.0

#: A model cell this much land or more is left out of the smoothed layer's blend.
LAND_FRACTION_THRESHOLD = 0.5

DISPLAY_RESOLUTION = 0.05

#: The model forecasts weekly, continuing on from its last input week.
FORECAST_STEP = pd.Timedelta(weeks=1)

# No-data value of the whole-percent GeoTIFFs kept for every run (``percent_gtiff``).
PERCENT_NODATA = 255

# No-data value of the forecast-minus-observed GeoTIFFs (``difference_gtiff``), int16 percentage points.
DIFF_NODATA = -32768


def to_cf_netcdf(data: Union[xr.DataArray, xr.Dataset], path: pathlib.Path) -> pathlib.Path:
    """
    Write gridded data as CF-1.8 NetCDF on the shared EPSG:4326 grid.

    Longitude is wrapped to -180..179 and sorted ascending, latitude sorted north first.
    Sorting is by coordinate label, so the data moves with its coordinates whichever
    convention it arrives in.

    Parameters
    ----------
    data : Union[xarray.DataArray, xarray.Dataset]
        Data with ``lat`` and ``lon`` coordinates in degrees (cell centres), longitude in
        either the 0..359 or -180..179 convention.
    path : pathlib.Path
        Where to write the file. Its directory is created if missing.

    Returns
    -------
    pathlib.Path
        The written file.
    """
    data = data.assign_coords(lon=((data.lon + 180) % 360) - 180)
    data = data.sortby("lon").sortby("lat", ascending=False)
    data = (data.rio.set_spatial_dims(x_dim="lon", y_dim="lat")
                .rio.write_crs("EPSG:4326")
                .rio.write_coordinate_system())
    if isinstance(data, xr.DataArray):
        data = data.to_dataset()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Readers pick the newest forecast by name, so write beside it and rename into place once complete.
    # "_temp" breaks the dated-name glob.
    temp_file = path.with_name(f"{path.stem}_temp{path.suffix}")
    data.assign_attrs(Conventions="CF-1.8").to_netcdf(temp_file, engine="netcdf4")
    temp_file.replace(path)
    return path


def forecast_to_nc(forecast: np.ndarray, inputs: xr.Dataset, out_dir: pathlib.Path) -> pathlib.Path:
    """
    Write the model's forecast as ``sic(time, lat, lon)``, dated from the data it was run on.

    Parameters
    ----------
    forecast : numpy.ndarray
        The model output, shape ``(node, week)``: one row per grid cell, latitude-major in
        the order of ``inputs.lat`` and ``inputs.lon``.
    inputs : xarray.Dataset
        The dataset the model was run on, as it was fed to the model. Its ``lat``/``lon``
        order defines the node order, and its last ``time`` is the week the forecast
        follows on from.
    out_dir : pathlib.Path
        Directory to write into.

    Returns
    -------
    pathlib.Path
        ``out_dir / "sic_forecast_<weeks>w_<YYYY-MM-DD of week 1>.nc"``.

    Raises
    ------
    ValueError
        If the forecast has a different number of nodes from the input grid.
    """
    n_weeks = forecast.shape[1]
    times = pd.date_range(pd.Timestamp(inputs.time.values[-1]) + FORECAST_STEP, periods=n_weeks, freq=FORECAST_STEP)
    sic = xr.DataArray(
        forecast.T.reshape(n_weeks, inputs.lat.size, inputs.lon.size).astype("float32"),
        dims=("time", "lat", "lon"),
        coords={"time": times, "lat": inputs.lat.values, "lon": inputs.lon.values},
        name=VARIABLE,
        attrs={"long_name": "Sea ice concentration", "standard_name": "sea_ice_area_fraction", "units": "1"},
    )
    sic = sic.where(sic <= FLAG_THRESHOLD)
    return to_cf_netcdf(sic, out_dir / f"sic_forecast_{n_weeks}w_{times[0]:%Y-%m-%d}.nc")


def nc_to_gtiff(nc_path: pathlib.Path, gtiff_path: pathlib.Path, week: Union[int, slice] = -1,
                variable: str = VARIABLE) -> pathlib.Path:
    """
    Write one time step of a forecast or model inputs file as the single-band GeoTIFF GeoServer publishes.

    Parameters
    ----------
    nc_path : pathlib.Path
        A ``(time, lat, lon)`` file in EPSG:4326, such as ``forecast_to_nc`` writes or one of the model's daily
        inputs. Its longitudes must span the globe, in either the 0..359 or -180..179 convention, and either
        latitude order.
    gtiff_path : pathlib.Path
        Where to write the GeoTIFF. Its stem becomes the GeoServer layer name when it is
        published from ``src/static/geo``.
    week : Union[int, slice]
        Index into ``time`` of the step to write (a week of the forecast, a day of the inputs); the last by default.
        A slice writes the mean of its steps.
    variable : str
        The variable to write; the forecast's by default.

    Returns
    -------
    pathlib.Path
        The written GeoTIFF.
    """
    with xr.open_dataset(nc_path, decode_coords="all") as dataset:
        sic = dataset[variable].isel(time=week)
        if "time" in sic.dims:
            sic = sic.mean("time", keep_attrs=True)
        # Normalise to -180..180, north up, whatever order the file is in, so GeoServer gets a standard grid.
        sic = sic.assign_coords(lon=((sic.lon + 180) % 360) - 180).sortby("lon").sortby("lat", ascending=False)
        # Copy the edge columns across the 180 line (last one to the far west, first one to the far east),
        # so the smoothing has a neighbour on both sides and draws no line at 180.
        west, east = sic.isel(lon=0), sic.isel(lon=-1)
        sic = xr.concat([east.assign_coords(lon=float(east.lon) - 360), sic,
                         west.assign_coords(lon=float(west.lon) + 360)], dim="lon")
        sic.rio.set_spatial_dims(x_dim="lon", y_dim="lat").rio.write_crs("EPSG:4326").rio.to_raster(
            gtiff_path, compress="LZW")
    return gtiff_path


def cells_polygons(nc_path: pathlib.Path, week: int) -> gpd.GeoDataFrame:
    """
    Make one square polygon per model cell of one forecast week, the same squares the raw layer draws as pixels.

    Parameters
    ----------
    nc_path : pathlib.Path
        A forecast ``sic(time, lat, lon)`` in EPSG:4326, as ``nc_to_gtiff`` takes it.
    week : int
        Index into ``time`` of the week.

    Returns
    -------
    geopandas.GeoDataFrame
        ``sic`` (0..1) and the cell, in EPSG:4326 on -180..180. Each cell is centred on its coordinates, as
        ``nc_to_gtiff`` writes it. Missing cells and cells under ``OPEN_WATER``, which the style draws clear, are
        left out.
    """
    with xr.open_dataset(nc_path) as dataset:
        sic = dataset[VARIABLE].isel(time=week).transpose("lat", "lon").load()
    half_lat, half_lon = abs(float(sic.lat[1] - sic.lat[0])) / 2, abs(float(sic.lon[1] - sic.lon[0])) / 2
    lat, lon = np.meshgrid(sic.lat.values, ((sic.lon.values + 180) % 360) - 180, indexing="ij")
    keep = sic.values >= OPEN_WATER  # False for NaN
    lat, lon = lat[keep], lon[keep]
    cells = shapely.box(lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat)
    return gpd.GeoDataFrame({VARIABLE: sic.values[keep]}, geometry=cells, crs="EPSG:4326")


def remove_land(grid: xr.DataArray, nsidc_path: pathlib.Path, resampling: Resampling) -> xr.DataArray:
    """
    Blank the cells of a georeferenced grid that NSIDC-0780 makes land, a lake or an ice shelf.

    Parameters
    ----------
    grid : xarray.DataArray
        A grid with a CRS, on any projection and resolution.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file. Cells off its grid are sea.
    resampling : rasterio.enums.Resampling
        How the mask is brought onto ``grid``: ``nearest`` for a grid as fine as the mask, ``average`` for a coarser
        one, whose cells are then land when ``LAND_FRACTION_THRESHOLD`` of them or more is.

    Returns
    -------
    xarray.DataArray
        ``grid`` with NaN on land.
    """
    land = land_mask_from_nsidc.not_sea(nsidc_path).rio.reproject_match(grid, resampling=resampling)
    return grid.where(~(land >= LAND_FRACTION_THRESHOLD)).rio.write_nodata(np.nan)


def display_gtiff(nc_path: pathlib.Path, gtiff_path: pathlib.Path, week: int, nsidc_path: pathlib.Path) -> pathlib.Path:
    """
    Write one week of the forecast blended onto a ``DISPLAY_RESOLUTION`` GeoTIFF, with the land cut out of it.

    The model's land cells take the value of their nearest sea cell before the blend, so what the model gives a land
    cell never reaches the sea beside it, and the sea inside a land cell is still drawn.

    Parameters
    ----------
    nc_path : pathlib.Path
        A forecast ``sic(time, lat, lon)`` in EPSG:4326, as ``nc_to_gtiff`` takes it.
    gtiff_path : pathlib.Path
        Where to write the GeoTIFF.
    week : int
        Index into ``time`` of the week to write.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file whose land, lakes and ice shelves are cut out. Points off its grid are sea.

    Returns
    -------
    pathlib.Path
        The written GeoTIFF: -180..180, NaN on land.
    """
    with rioxarray.open_rasterio(nc_to_gtiff(nc_path, gtiff_path, week), masked=True) as cells:
        sea_cells = remove_land(cells.load(), nsidc_path, Resampling.average).rio.interpolate_na().astype("float32")
    smooth = sea_cells.rio.reproject(sea_cells.rio.crs, resolution=DISPLAY_RESOLUTION, resampling=Resampling.bilinear)
    smooth = smooth.sel(x=slice(-180, 180), y=slice(90, -90))
    remove_land(smooth, nsidc_path, Resampling.nearest).rio.to_raster(gtiff_path, compress="LZW")
    return gtiff_path


def cells_gtiff(nc_path: pathlib.Path, gtiff_path: pathlib.Path, week: int, nsidc_path: pathlib.Path) -> pathlib.Path:
    """
    Write one week on the model's own 1° cells, values untouched, with only the land cells cut out.

    Unlike ``display_gtiff`` nothing is blended or filled in, so observations are shown as they were measured.

    Parameters
    ----------
    nc_path : pathlib.Path
        A ``sic(time, lat, lon)`` in EPSG:4326, as ``nc_to_gtiff`` takes it.
    gtiff_path : pathlib.Path
        Where to write the GeoTIFF.
    week : int
        Index into ``time`` of the week to write.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file whose land, lakes and ice shelves are cut out, as for ``display_gtiff``'s blend.

    Returns
    -------
    pathlib.Path
        The written GeoTIFF: 1° cells, NaN on land.
    """
    with rioxarray.open_rasterio(nc_to_gtiff(nc_path, gtiff_path, week), masked=True) as cells:
        sea_cells = remove_land(cells.load(), nsidc_path, Resampling.average)
    sea_cells.rio.to_raster(gtiff_path, compress="LZW")
    return gtiff_path


def percent_gtiff(gtiff_path: pathlib.Path) -> pathlib.Path:
    """
    Rewrite a ``display_gtiff`` or ``cells_gtiff`` GeoTIFF as whole percents, about fifty times smaller, for layers
    kept for every run.

    Parameters
    ----------
    gtiff_path : pathlib.Path
        The GeoTIFF to rewrite in place, concentration 0..1 and NaN on land.

    Returns
    -------
    pathlib.Path
        The same file: uint8 0..100, rounded down, ``PERCENT_NODATA`` on land, drawn with
        ``sic_forecast_8w_percent.sld``.
    """
    with rioxarray.open_rasterio(gtiff_path, masked=True) as grid:
        # Rounded down, a value is in the same colour band of the style as before: its bounds are whole percents.
        # The nudge keeps a whole percent stored just under itself in float32 (0.3 is 0.29999998) from dropping one.
        percent = np.floor(grid.load() * 100 + 1e-3).fillna(PERCENT_NODATA).astype("uint8")
    percent.encoding.clear()
    percent.rio.write_nodata(PERCENT_NODATA, inplace=True).rio.to_raster(gtiff_path, compress="DEFLATE", predictor=2)
    return gtiff_path


def difference_gtiff(forecast_gtiff: pathlib.Path, observed_gtiff: pathlib.Path,
                     gtiff_path: pathlib.Path) -> pathlib.Path:
    """
    Write a forecast week minus what was observed that week, both GeoTIFFs on the same grid.

    Parameters
    ----------
    forecast_gtiff : pathlib.Path
        The forecast week, concentration 0..1 and NaN on land.
    observed_gtiff : pathlib.Path
        The observed week, likewise.
    gtiff_path : pathlib.Path
        Where to write the difference.

    Returns
    -------
    pathlib.Path
        ``gtiff_path``: int16 percentage points, negative where the forecast had too little ice, ``DIFF_NODATA``
        where either is missing, drawn with ``sic_forecast_diff.sld``. Rounded from the full values, so it can be one
        point off the difference of the two rounded-down layers shown beside it.

    Raises
    ------
    ValueError
        If the two are not on the same cells.
    """
    with rioxarray.open_rasterio(forecast_gtiff, masked=True) as forecast, \
            rioxarray.open_rasterio(observed_gtiff, masked=True) as observed:
        forecast, observed = forecast.load(), observed.load()
        # The same cells, to float rounding (the inputs and the forecast write their longitudes differently). A grid
        # that really differs would leave an empty layer, which is never redone, so it fails here instead.
        same_cells = forecast.shape == observed.shape and np.allclose(forecast.x, observed.x) and np.allclose(
            forecast.y, observed.y)
        if not same_cells:
            raise ValueError(f"Forecast and observed grids differ: {forecast_gtiff.name}, {observed_gtiff.name}")
        forecast, observed = xr.align(forecast, observed, join="override")
        diff = np.round((forecast - observed) * 100).fillna(DIFF_NODATA).astype("int16")
    diff.encoding.clear()
    diff.rio.write_nodata(DIFF_NODATA, inplace=True).rio.to_raster(gtiff_path, compress="DEFLATE", predictor=2)
    return gtiff_path
