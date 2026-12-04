"""``zarr_perf_inventory`` — pixel size, chunks, shards."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr
import zarr

from geoaicubes.perf import zarr_perf_inventory


@pytest.fixture
def tiny_store(tmp_path):
    path = tmp_path / "tiny.zarr"
    ds = xr.Dataset(
        {
            "data": (
                ("y", "x"),
                np.arange(64, dtype="uint8").reshape(8, 8),
            )
        },
        coords={"y": np.arange(8.0), "x": np.arange(8.0)},
    )
    ds["spatial_ref"] = xr.DataArray(
        0,
        attrs={
            "GeoTransform": "0.0 1.0 0.0 8.0 0.0 -1.0",
            "crs_wkt": 'PROJCS["ETRS89 / UTM zone 31N"]',
        },
    )
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (4, 4)}},
    )
    # Ensure consolidated metadata exposes chunk_grid for the inventory reader.
    zarr.consolidate_metadata(str(path))
    return path


def test_zarr_perf_inventory_local_path(tiny_store) -> None:
    report = zarr_perf_inventory(
        tiny_store, label="tiny", first_read=False, verbose=False
    )
    assert report["label"] == "tiny"
    assert report["logical"]["pixel_size_m"]["x"] == 1.0
    assert report["logical"]["perf_windows"]["256_px_side_m"] == 256.0
    phys = report["arrays_physical"]["data"]
    assert phys["chunk_shape"] == [4, 4]
    assert phys["num_chunks"] == 4
