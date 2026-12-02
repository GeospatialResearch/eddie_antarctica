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
Publish the sea ice forecast to GeoServer as map layers: step 4 of the weekly pipeline.

The weekly layer names never change, so the layers Terria already shows follow the newest forecast. Every run is
also kept under its own dated names for the runs folder.
"""
import logging
import pathlib
import tempfile

import xarray as xr

from eddie import geoserver
from eddie_antarctica.sea_ice.model import sic_data_from_nc, sic_to_nc
from eddie_antarctica.sea_ice.sea_ice_forecast_layer import forecast_run, layer_name, run_layer_name

log = logging.getLogger(__name__)


def add_forecast_to_geoserver(nc_path: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Publish each forecast week as two layers (``sea_ice_forecast_layer.layer_name``), which Run Analysis shows.

    The raw layer is the model output as it is. The other blends between the model's sea cells and has the land
    cut out of it. Then every run beside it that GeoServer does not hold yet, this one included, is published by its
    own dates (``add_runs_to_geoserver``).

    Parameters
    ----------
    nc_path : pathlib.Path
        A forecast written by ``sic_gnn_model.main``.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.display_gtiff`` cuts the blended layer with.
    """
    with xr.open_dataset(nc_path) as dataset:
        n_weeks = dataset.sizes["time"]
    # add_gtiff_to_geoserver copies the file into GeoServer's data dir, so the week GeoTIFFs are throwaway.
    with tempfile.TemporaryDirectory() as tmp_dir:
        for week in range(1, n_weeks + 1):
            smooth = sic_to_nc.display_gtiff(nc_path, pathlib.Path(tmp_dir) / f"{layer_name(week)}.tif", week - 1,
                                             nsidc_path)
            raw = sic_to_nc.nc_to_gtiff(nc_path, pathlib.Path(tmp_dir) / f"{layer_name(week, raw=True)}.tif", week - 1)
            for gtiff in (smooth, raw):
                geoserver.add_gtiff_to_geoserver(gtiff, geoserver.Workspaces.STATIC_FILES_WORKSPACE, gtiff.stem)
    add_runs_to_geoserver(nc_path.parent, nsidc_path)


def add_runs_to_geoserver(directory: pathlib.Path, nsidc_path: pathlib.Path) -> None:
    """
    Publish each forecast run's weeks as blended layers named for its week 1 date (``run_layer_name``), once.

    They are kept as whole percents (``sic_to_nc.percent_gtiff``), so a year of runs fits in a few hundred MB.

    A run is skipped when its last week's layer is already in GeoServer: that layer is published last. A run that
    can't be read is logged and skipped, so it doesn't hold back the runs after it.

    Parameters
    ----------
    directory : pathlib.Path
        Where the weekly forecast task writes its NetCDF files.
    nsidc_path : pathlib.Path
        The NSIDC-0780 file ``sic_to_nc.display_gtiff`` cuts the layers with.
    """
    workspace = geoserver.Workspaces.STATIC_FILES_WORKSPACE
    published = set(geoserver.raster_layers.get_workspace_raster_layers(workspace))
    with tempfile.TemporaryDirectory() as tmp_dir:
        for forecast in sorted(directory.glob(sic_data_from_nc.FORECAST_GLOB)):
            n_weeks, week1 = forecast_run(forecast)
            if run_layer_name(n_weeks, week1) in published:
                continue
            try:
                for week in range(1, n_weeks + 1):
                    name = run_layer_name(week, week1)
                    gtiff = sic_to_nc.percent_gtiff(sic_to_nc.display_gtiff(
                        forecast, pathlib.Path(tmp_dir) / f"{name}.tif", week - 1, nsidc_path))
                    geoserver.add_gtiff_to_geoserver(gtiff, workspace, gtiff.stem)
            except (OSError, ValueError):
                log.warning("Sea ice forecast run %s not published", forecast, exc_info=True)
