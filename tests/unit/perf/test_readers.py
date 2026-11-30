"""The shard-vs-inner distinction is the highest-risk detail in the harness."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.perf.readers import (
    READERS,
    inner_chunk_map,
    open_handle,
    outer_chunk_map,
)


@pytest.fixture(scope="module")
def sharded_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("store") / "demo.zarr"
    rng = np.random.default_rng(0)
    data = rng.integers(0, 2000, (4, 128, 128)).astype("uint16")
    ds = xr.Dataset(
        {"data": (("time", "y", "x"), data)},
        coords={"time": np.arange(4), "y": np.arange(128.0), "x": np.arange(128.0)},
    )
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (1, 32, 32), "shards": (1, 128, 128)}},
    )
    return path


def test_inner_chunk_map_returns_inner_not_shard(sharded_path) -> None:
    """The shard is 128, the decode unit is 32 — read planning needs 32."""
    inner = inner_chunk_map(sharded_path)
    outer = outer_chunk_map(sharded_path)

    assert inner["y"] == 32
    assert inner["x"] == 32
    assert inner["time"] == 1

    assert outer["y"] == 128
    assert outer["x"] == 128
    assert outer["time"] == 1

    ds = xr.open_zarr(sharded_path, consolidated=True, chunks=None)
    try:
        # xarray exposes the DECODE unit, not the stored object size.
        assert ds.data.encoding["chunks"] == (1, 32, 32)
    finally:
        ds.close()


@pytest.mark.parametrize("reader_id", sorted(READERS))
def test_all_readers_return_identical_values(sharded_path, reader_id) -> None:
    handle = open_handle(sharded_path, READERS[reader_id])
    try:
        arr = handle.fetch("data", {"time": 0, "y": slice(10, 40), "x": slice(10, 40)})
    finally:
        handle.close()

    reference_ds = xr.open_zarr(sharded_path, consolidated=True, chunks=None)
    try:
        expected = reference_ds.data.isel(
            time=0, y=slice(10, 40), x=slice(10, 40)
        ).values
    finally:
        reference_ds.close()
    np.testing.assert_array_equal(arr, expected)


def test_reader_ids_are_complete() -> None:
    assert set(READERS) == {"numpy", "dask-storage", "dask-native", "zarr-direct"}


def test_reader_chunk_semantics() -> None:
    assert READERS["dask-native"].chunks == {}
    assert READERS["numpy"].chunks is None
    assert READERS["dask-storage"].chunks == "storage"


def test_zarr_direct_ignores_extra_dims(sharded_path) -> None:
    """A direct handle indexes only the dimensions the array actually has."""
    handle = open_handle(sharded_path, READERS["zarr-direct"])
    try:
        arr = handle.fetch("data", {"y": slice(0, 4), "x": slice(0, 4)})
    finally:
        handle.close()
    assert arr.shape == (4, 4, 4)


def test_zarr_direct_returns_plain_ndarray(sharded_path) -> None:
    handle = open_handle(sharded_path, READERS["zarr-direct"])
    try:
        arr = handle.fetch("data", {"time": 0, "y": slice(0, 4), "x": slice(0, 4)})
    finally:
        handle.close()
    assert isinstance(arr, np.ndarray)


def test_s3_storage_options_disable_caching() -> None:
    """Read-ahead would inflate byte counts; instance reuse would leak warmth."""
    from geoaicubes.perf.readers import s3_storage_options

    class _S3:
        access_key_id = "id"
        secret_access_key = "secret"
        endpoint_url = "https://example.invalid"
        region = "gra"
        use_ssl = True

    options = s3_storage_options(_S3())
    assert options["default_cache_type"] == "none"
    assert options["use_listings_cache"] is False
    assert options["skip_instance_cache"] is True
    assert options["config_kwargs"]["s3"]["addressing_style"] == "path"


def test_is_remote_distinguishes_uris_from_paths() -> None:
    from pathlib import Path

    from geoaicubes.perf.readers import is_remote

    assert is_remote("s3://bucket/prefix/store.zarr/")
    assert is_remote("https://example.org/store.zarr")
    assert not is_remote(Path("/tmp/store.zarr"))
    assert not is_remote("/tmp/store.zarr")


def test_s3_storage_options_derive_ssl_from_scheme() -> None:
    """An https endpoint must never be contacted in plaintext."""
    from geoaicubes.perf.readers import s3_storage_options

    class _S3:
        access_key_id = "id"
        secret_access_key = "secret"
        region = "gra"
        use_ssl = False  # deliberately wrong

        def __init__(self, endpoint: str) -> None:
            self.endpoint_url = endpoint

    assert s3_storage_options(_S3("https://s3.example.net"))["use_ssl"] is True
    assert s3_storage_options(_S3("http://localhost:9000"))["use_ssl"] is False
