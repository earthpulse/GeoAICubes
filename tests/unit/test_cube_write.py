"""Delivered-cube write helpers (base store only)."""

from __future__ import annotations

import numpy as np
import xarray as xr

from geoaicubes.io.cube_write import (
    LAYOUT_CHUNKED_TYX,
    single_time_raster_dataset,
    write_base_cube,
)
from geoaicubes.io.zarr_derive import encoding_subset


def test_single_time_raster_dataset() -> None:
    template = xr.Dataset(
        data_vars={
            "data": (
                ("time", "y", "x"),
                np.zeros((2, 3, 4), dtype=np.uint8),
            )
        },
        coords={
            "time": [np.datetime64("2024-01-01"), np.datetime64("2023-01-01")],
            "y": np.arange(3),
            "x": np.arange(4),
        },
    )
    template["data"].attrs["long_name"] = "class raster"

    raster = np.ones((3, 4), dtype=np.uint8) * 7
    out = single_time_raster_dataset(
        template,
        raster,
        np.datetime64("2025-01-01"),
        derived_note="test",
    )
    assert out["data"].shape == (1, 3, 4)
    assert out.attrs["geoaicubes_derived"] == "test"
    assert out["data"].attrs["long_name"] == "class raster"
    np.testing.assert_array_equal(out["data"].values[0], raster)


def test_encoding_subset_drops_xarray_only_keys() -> None:
    enc = encoding_subset(
        {
            "chunks": (1, 512, 512),
            "source": "/data/foo.zarr",
            "coordinates": "spatial_ref",
            "preferred_chunks": {"time": 1},
        }
    )
    assert enc == {"chunks": (1, 512, 512)}


def test_write_base_cube_with_template_encoding(tmp_path) -> None:
    template = xr.Dataset(
        data_vars={
            "data": (("time", "y", "x"), np.zeros((1, 2, 4), dtype=np.uint8)),
        },
        coords={
            "time": [np.datetime64("2024-01-01")],
            "y": [0, 1],
            "x": [0, 1, 2, 3],
        },
    )
    template["data"].encoding = {
        "chunks": (1, 512, 512),
        "coordinates": "spatial_ref",
        "source": "/ignored",
    }
    out_ds = single_time_raster_dataset(
        template,
        np.ones((2, 4), dtype=np.uint8),
        np.datetime64("2025-01-01"),
    )
    dest = tmp_path / "derived.zarr"
    write_base_cube(
        out_ds,
        dest,
        encoding_template=template,
        layout=LAYOUT_CHUNKED_TYX,
    )
    back = xr.open_zarr(dest)
    try:
        assert back["data"].shape == (1, 2, 4)
    finally:
        back.close()


def test_write_base_cube_roundtrip(tmp_path) -> None:
    ds = xr.Dataset(
        data_vars={
            "data": (("time", "y", "x"), np.arange(8, dtype=np.uint8).reshape(1, 2, 4))
        },
        coords={
            "time": [np.datetime64("2025-01-01")],
            "y": [0, 1],
            "x": [0, 1, 2, 3],
        },
    )
    dest = tmp_path / "test_out.zarr"
    write_base_cube(ds, dest, layout=LAYOUT_CHUNKED_TYX)
    back = xr.open_zarr(dest)
    try:
        np.testing.assert_array_equal(back["data"].values, ds["data"].values)
    finally:
        back.close()
