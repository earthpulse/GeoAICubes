"""Unit tests for generic Zarr derivation helpers."""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr

from geoaicubes.io.zarr_derive import (
    assign_band_labels,
    attach_categorical_metadata,
    class_colormap_and_legend,
    merge_on_time,
    merge_zarr_on_time,
    relabel_band_dimension,
    write_zarr_v3,
)


@pytest.fixture
def four_band_cube() -> xr.Dataset:
    data = np.zeros((4, 2, 2), dtype=np.uint8)
    data[0, 0, 0] = 11
    data[2, 0, 0] = 99
    return xr.Dataset(
        {"data": (("bands", "y", "x"), data)},
        coords={"bands": ["BLU", "GRN", "RED", "NIR"], "y": [0, 1], "x": [0, 1]},
    )


def test_assign_band_labels_keeps_pixels(four_band_cube: xr.Dataset) -> None:
    out = assign_band_labels(four_band_cube, ("RED", "GRN", "BLU", "NIR"))
    assert list(out.coords["bands"].values) == ["RED", "GRN", "BLU", "NIR"]
    assert out["data"].values[0, 0, 0] == 11
    assert out["data"].values[2, 0, 0] == 99


def test_merge_on_time(four_band_cube: xr.Dataset) -> None:
    b = four_band_cube.copy(deep=True)
    merged = merge_on_time(
        [four_band_cube, b],
        ["2024-01-01", "2025-01-01"],
        dim_order=("time", "bands", "y", "x"),
    )
    assert merged.sizes["time"] == 2
    assert tuple(merged.dims) == ("time", "bands", "y", "x")


def test_relabel_band_dimension() -> None:
    ds = xr.Dataset(
        {"data": (("band", "y"), np.arange(4, dtype=np.uint16).reshape(2, 2))},
        coords={"band": [0, 1], "y": [0, 1]},
    )
    out = relabel_band_dimension(ds, ["B02", "B03"], string_width=3)
    assert "bands" in out.dims
    assert list(out.coords["bands"].values) == ["B02", "B03"]


def test_resilient_merge_consolidated_time(tmp_path) -> None:
    def cube(val: int) -> xr.Dataset:
        return xr.Dataset(
            {
                "data": (
                    ("bands", "y", "x"),
                    np.full((2, 2, 2), val, dtype=np.uint8),
                )
            },
            coords={"bands": ["A", "B"], "y": [0, 1], "x": [0, 1]},
        )

    a = tmp_path / "a.zarr"
    b = tmp_path / "b.zarr"
    write_zarr_v3(cube(1), a, encoding={})
    write_zarr_v3(cube(2), b, encoding={})
    out = tmp_path / "merged.zarr"
    merge_zarr_on_time(
        [a, b],
        ["2024-01-01", "2025-01-01"],
        out,
        dim_order=("time", "bands", "y", "x"),
        allow_damaged_chunks=True,
    )
    with xr.open_zarr(out, consolidated=True) as ds:
        assert ds.sizes["time"] == 2
        assert int(ds["data"].isel(time=0, bands=0, y=0, x=0).values) == 1
        assert int(ds["data"].isel(time=1, bands=0, y=0, x=0).values) == 2


def test_categorical_metadata_json() -> None:
    ds = xr.Dataset({"data": (("y", "x"), np.array([[1, 2], [0, 1]], dtype=np.uint8))})
    classes = {0: "nodata", 1: "forest", 2: "water"}
    out = attach_categorical_metadata(ds, "data", classes, long_name="demo")
    _, legend = class_colormap_and_legend(classes)
    assert len(legend) == 2
    assert "geoaicubes_colormap" in out["data"].attrs
    assert json.loads(out["data"].attrs["geoaicubes_legend"])[0]["value"] == 1
