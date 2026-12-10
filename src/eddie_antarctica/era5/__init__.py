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
Input data fetching: download NSIDC + ERA5 and put them on one 1-degree grid.

Kept apart from the domains that read it, and importing none of them, so it can move into a weather module.
"""
import numpy as np

#: The 50 x 360 1-degree grid every input is put on, in its native order: latitude ascending, longitude 0..359.
#: Each label is the south-west corner of the 4 x 4 block of 0.25-degree cells averaged into it,
#: as the sea ice model's training data was built (``sic_data_from_nsidc.regrid_to_1deg``,
#: ``sic_data_from_era5.era5_to_1deg``).
MODEL_LAT = np.arange(-90, -40, dtype="float64")
MODEL_LON = np.arange(0, 360, dtype="float64")
