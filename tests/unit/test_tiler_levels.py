"""Level selection must actually reach the reader, not just exist as a helper.

The first attempt put the logic in a ``tile_group_for`` helper and wired it nowhere, so
every tile kept reading full resolution while the overviews sat unused. These tests
fail if that regresses.
"""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.api.tiles import (
    LevelAwareReader,
    build_tiler,
    level_reader_params,
    tile_group_for,
)
from geoaicubes.io.overviews import build_level

ORIGIN_X, ORIGIN_Y = 500000.0, 4600000.0


@pytest.fixture
def pyramid(tmp_path):
    path = tmp_path / "pyr.zarr"
    size = 128
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), np.ones((1, 1, size, size), "uint8"))},
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(size) - 0.5,
            "x": ORIGIN_X + np.arange(size) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    build_level(path, factor=8)
    build_level(path, factor=64)
    return path


def test_factory_uses_the_level_aware_reader() -> None:
    """If this regresses, overviews stop being served and nobody notices."""
    tiler = build_tiler()
    assert tiler.reader is LevelAwareReader


def test_factory_overrides_reader_dependency() -> None:
    """The reader dependency is the hook titiler actually invokes.

    ``path_dependency`` looked right but is never called - the route closure captured
    it at class-definition time - so overriding it silently did nothing.
    """
    tiler = build_tiler()
    assert tiler.reader_dependency is level_reader_params


def test_tile_group_for_picks_by_zoom(pyramid) -> None:
    assert tile_group_for(str(pyramid), tile_z=10) == "overviews/L64"
    assert tile_group_for(str(pyramid), tile_z=13) == "overviews/L8"


def test_tile_group_for_near_native_returns_none(pyramid) -> None:
    """z18 is finer than the 1 m base, so no overview helps."""
    assert tile_group_for(str(pyramid), tile_z=18) is None


def test_tile_group_for_honours_explicit_group(pyramid) -> None:
    assert (
        tile_group_for(str(pyramid), tile_z=10, group="overviews/L8") == "overviews/L8"
    )


def test_tile_group_for_disabled(pyramid) -> None:
    assert tile_group_for(str(pyramid), tile_z=10, auto_level=False) is None


def test_tile_group_for_no_zoom(pyramid) -> None:
    """Info/tilejson routes carry no zoom; they get the base array."""
    assert tile_group_for(str(pyramid), tile_z=None) is None


def test_tile_group_for_store_without_pyramid(tmp_path) -> None:
    path = tmp_path / "flat.zarr"
    ds = xr.Dataset(
        {"data": (("y", "x"), np.ones((16, 16), "uint8"))},
        coords={
            "y": ORIGIN_Y - np.arange(16) - 0.5,
            "x": ORIGIN_X + np.arange(16) + 0.5,
        },
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    assert tile_group_for(str(path), tile_z=10) is None


def test_without_zoom_no_group_is_selected(pyramid) -> None:
    """Info/tilejson routes carry no zoom and must not be given a level."""
    assert tile_group_for(str(pyramid), tile_z=None) is None


def test_dependency_resolves_level_from_request_zoom(pyramid) -> None:
    """End-to-end through the real dependency, reading z from path_params."""
    from starlette.requests import Request

    scope = {"type": "http", "path_params": {"z": "10"}}
    params = level_reader_params(Request(scope), url=str(pyramid), variable="data")
    assert params.group == "overviews/L64"


def test_dependency_without_zoom_uses_base(pyramid) -> None:
    from starlette.requests import Request

    scope = {"type": "http", "path_params": {}}
    params = level_reader_params(Request(scope), url=str(pyramid), variable="data")
    assert params.group is None


def test_dependency_honours_explicit_group(pyramid) -> None:
    from starlette.requests import Request

    scope = {"type": "http", "path_params": {"z": "10"}}
    params = level_reader_params(
        Request(scope), url=str(pyramid), variable="data", group="overviews/L8"
    )
    assert params.group == "overviews/L8"


def test_reader_params_as_dict_omits_src_path(pyramid) -> None:
    """Including src_path raises 'got multiple values' when the reader is built."""
    from starlette.requests import Request

    scope = {"type": "http", "path_params": {"z": "10"}}
    d = level_reader_params(Request(scope), url=str(pyramid), variable="data").as_dict()
    assert "src_path" not in d
    assert "url" not in d
