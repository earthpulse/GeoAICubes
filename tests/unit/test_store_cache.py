"""The store cache exists to stop paying open cost per request."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.io.store_cache import (
    StoreCache,
    build_store,
    is_remote,
    open_cached,
    overview_group,
    remote_options,
)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "cached.zarr"
    ds = xr.Dataset(
        {"data": (("y", "x"), np.arange(16, dtype="uint8").reshape(4, 4))},
        coords={"y": np.arange(4.0), "x": np.arange(4.0)},
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    return path


def test_same_dataset_is_returned_twice(store) -> None:
    cache = StoreCache()
    try:
        first = cache.get(store)
        second = cache.get(store)
        assert first is second
        assert len(cache) == 1
    finally:
        cache.clear()


def test_release_closes_on_last_reference(store) -> None:
    cache = StoreCache()
    cache.get(store)
    cache.get(store)
    cache.release(store)
    assert len(cache) == 1  # one reference still held
    cache.release(store)
    assert len(cache) == 0


def test_release_unknown_key_is_a_noop(store) -> None:
    cache = StoreCache()
    cache.release(store)  # must not raise
    assert len(cache) == 0


def test_open_cached_shares_across_calls(store) -> None:
    from geoaicubes.io.store_cache import _CACHE

    _CACHE.clear()
    try:
        a = open_cached(store)
        b = open_cached(store)
        assert a is b
    finally:
        _CACHE.clear()


def test_clear_closes_everything(store) -> None:
    cache = StoreCache()
    cache.get(store)
    cache.clear()
    assert len(cache) == 0


def test_local_store_is_the_plain_path(tmp_path) -> None:
    assert build_store(tmp_path) == tmp_path


def test_is_remote_distinguishes_uris() -> None:
    from pathlib import Path

    assert is_remote("s3://bucket/store.zarr")
    assert not is_remote("/tmp/store.zarr")
    assert not is_remote(Path("/tmp/x"))


def test_remote_options_reuse_the_instance_pool() -> None:
    """The whole point: do not build a new client per call."""
    from geoaicubes.config import get_s3_settings

    try:
        get_s3_settings.cache_clear()
    except Exception:
        pass
    opts = remote_options()
    assert opts["skip_instance_cache"] is False
    assert opts["default_cache_type"] == "none"  # still no read-ahead


def test_overview_group_naming() -> None:
    assert overview_group("overviews", 2) == "overviews/L2"


def test_lock_is_stable_per_dataset(store) -> None:
    cache = StoreCache()
    try:
        assert cache.lock_for(store) is cache.lock_for(store)
    finally:
        cache.clear()
