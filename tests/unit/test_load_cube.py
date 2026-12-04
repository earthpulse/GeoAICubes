"""Public ``load_cube`` / ``cube_target`` entry points."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes import cube_target, list_cubes, load_cube
from geoaicubes.config import StoreAccess


@pytest.fixture
def local_store(tmp_path):
    name = "demo.zarr"
    path = tmp_path / name
    ds = xr.Dataset(
        {"data": (("y", "x"), np.arange(16, dtype="uint8").reshape(4, 4))},
        coords={"y": np.arange(4.0), "x": np.arange(4.0)},
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    return tmp_path, name


def test_list_cubes_local(local_store) -> None:
    root, name = local_store
    (root / "not-a-cube").mkdir()
    access = StoreAccess.filesystem(root)
    assert list_cubes(access=access) == [name]


def test_cube_target_local(local_store) -> None:
    root, name = local_store
    access = StoreAccess.filesystem(root)
    target = cube_target(name, access=access)
    assert target == root / name


def test_load_cube_local(local_store) -> None:
    root, name = local_store
    access = StoreAccess.filesystem(root)
    with load_cube(name, access=access) as ds:
        assert "data" in ds
        assert ds["data"].shape == (4, 4)
        np.testing.assert_array_equal(ds["data"].values[0, :2], [0, 1])
