"""``dataarray_block_reader`` slabs."""

from __future__ import annotations

import numpy as np
import xarray as xr

from geoaicubes.processing.patches import dataarray_block_reader


def test_dataarray_block_reader_bands_first() -> None:
    da = xr.DataArray(
        np.arange(2 * 4 * 4, dtype=np.float32).reshape(2, 4, 4),
        dims=("bands", "y", "x"),
    )
    read = dataarray_block_reader(da)
    slab = read(0, 2, 1, 3)
    assert slab.shape == (2, 2, 2)
    np.testing.assert_array_equal(slab, da.isel(y=slice(0, 2), x=slice(1, 3)).values)
