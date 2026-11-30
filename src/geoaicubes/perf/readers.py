"""Reader strategies. Storage layout and reader config are independent axes.

Measured on the merged orto store (local, warm) for the same 256^2
single-band window:

    chunks=None (numpy)      ~4.8 ms
    chunks={}   (dask)      ~18.5 ms

Dask spends ~15 ms building and optimising a graph over 4096-wide chunk
tuples. Through the viewer TILE path the ordering INVERTS: z13 is ~3.4 s with
dask and ~56 s with numpy, because a numpy array forces materialising the
clipped extent. Never average latency across readers, and never pick one
reader for both jobs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
import xarray as xr
import zarr
from zarr.codecs import ShardingCodec

logger = logging.getLogger(__name__)

# A store lives either on local disk or in an object store.
StoreTarget = Path | str

ReaderId = Literal["numpy", "dask-storage", "dask-native", "zarr-direct"]


def is_remote(target: StoreTarget) -> bool:
    """True for object-store URIs, False for local paths."""
    return isinstance(target, str) and "://" in target


@dataclass(frozen=True, slots=True)
class ReaderSpec:
    id: ReaderId
    chunks: Any = None
    consolidated: bool = True


READERS: dict[str, ReaderSpec] = {
    # Dense numpy arrays: fastest for small windowed isel, catastrophic for tiles.
    "numpy": ReaderSpec("numpy", chunks=None),
    # Dask aligned to the inner (decode) chunk, not the outer shard.
    "dask-storage": ReaderSpec("dask-storage", chunks="storage"),
    # chunks={} — what open_zarr_lazy/tiler paths get by default today.
    "dask-native": ReaderSpec("dask-native", chunks={}),
    # Pure-I/O floor: zarr only, no xarray, no Dask.
    "zarr-direct": ReaderSpec("zarr-direct", chunks="direct"),
}


class StoreHandle(Protocol):
    def fetch(self, var: str, indexers: dict[str, Any]) -> np.ndarray: ...

    def close(self) -> None: ...


def build_store(target: StoreTarget, consolidated: bool = True) -> Any:
    """Open a whole-group store for xarray: ``FsspecStore`` remotely, path locally.

    Remote options deliberately disable caching and instance reuse so a run's
    request counts and cache state mean what the labels claim.
    """
    if is_remote(target):
        from zarr.storage import FsspecStore

        from geoaicubes.config import get_s3_settings

        cfg = get_s3_settings()
        return FsspecStore.from_url(
            str(target), read_only=True, storage_options=s3_storage_options(cfg)
        )
    return target


def _open_array(target: StoreTarget, var: str) -> zarr.Array:
    """Open one array for metadata inspection, local or remote."""
    if not is_remote(target):
        return zarr.open_array(Path(target) / var, mode="r")
    return zarr.open_array(build_store(target), path=var, mode="r")


def _chunk_maps(
    target: StoreTarget, var: str = "data"
) -> tuple[dict[str, int], dict[str, int]]:
    """(inner, outer) chunk shape per dimension — one round trip on remote stores."""
    arr = _open_array(target, var)
    dims = tuple(arr.metadata.dimension_names)
    outer_raw = tuple(int(s) for s in arr.metadata.chunk_grid.chunk_shape)
    inner_raw: tuple[int, ...] | None = None
    for codec in arr.metadata.codecs:
        if isinstance(codec, ShardingCodec):
            inner_raw = tuple(int(s) for s in codec.chunk_shape)
            break
    if inner_raw is None:
        inner_raw = outer_raw
    return dict(zip(dims, inner_raw, strict=True)), dict(
        zip(dims, outer_raw, strict=True)
    )


def inner_chunk_map(target: StoreTarget, var: str = "data") -> dict[str, int]:
    """Inner (decode-unit) chunk shape per dimension, from the sharding codec.

    For a sharded array the outer ``chunk_grid`` is the stored object (4096 for
    orto) while the sharding codec's ``chunk_shape`` is what actually gets
    decompressed (512). Dask chunking must follow the decode unit, not the
    object size, or every task pulls a 60 MB object.

    Note: xarray's ``encoding["chunks"]`` also reports the inner shape, so it
    is *not* a way to discover the shard. Use ``outer_chunk_map`` for that.
    """
    inner, _ = _chunk_maps(target, var)
    return inner


def outer_chunk_map(target: StoreTarget, var: str = "data") -> dict[str, int]:
    """Outer chunk shape — one stored object per chunk (the shard when sharded)."""
    _, outer = _chunk_maps(target, var)
    return outer


class XarrayHandle:
    """xarray-backed handle for the numpy and Dask readers."""

    def __init__(self, ds: xr.Dataset, spec: ReaderSpec) -> None:
        self._ds = ds
        self.spec = spec

    def fetch(self, var: str, indexers: dict[str, Any]) -> np.ndarray:
        selected = self._ds[var].isel(indexers)
        data = selected.data
        if hasattr(data, "compute"):
            return np.asarray(selected.compute().values)
        return np.asarray(selected.values)

    def close(self) -> None:
        self._ds.close()


class ZarrDirectHandle:
    """zarr only — the I/O floor, with no xarray or Dask overhead."""

    def __init__(self, target: StoreTarget, var: str = "data") -> None:
        if is_remote(target):
            self._arr = zarr.open_array(build_store(target), path=var, mode="r")
        else:
            self._arr = zarr.open_array(Path(target) / var, mode="r")
        self.spec = READERS["zarr-direct"]
        self._dims = tuple(self._arr.metadata.dimension_names)

    def fetch(self, var: str, indexers: dict[str, Any]) -> np.ndarray:
        idx = tuple(indexers.get(dim, slice(None)) for dim in self._dims)
        return np.asarray(self._arr[idx])

    def close(self) -> None:
        return None


def open_handle(
    target: StoreTarget, spec: ReaderSpec, var: str = "data"
) -> StoreHandle:
    """Open a store with one reader strategy, local or remote.

    The reader axis is orthogonal to the storage axis: the same four strategies
    apply on disk and over HTTP, so cloud and local numbers are comparable.
    """
    if spec.id == "zarr-direct":
        return ZarrDirectHandle(target, var)
    chunks = inner_chunk_map(target, var) if spec.chunks == "storage" else spec.chunks
    store = build_store(target, consolidated=spec.consolidated)
    ds = xr.open_zarr(store, consolidated=spec.consolidated, chunks=chunks)
    return XarrayHandle(ds, spec)


def s3_storage_options(s3: Any) -> dict[str, Any]:
    """s3fs options that keep request counts honest.

    ``default_cache_type`` defaults to None (no caching) — pin it explicitly so
    read-ahead cannot inflate byte counts. ``skip_instance_cache`` stops
    fsspec reusing a warm filesystem across nominally cold runs.

    ``use_ssl`` is derived from the endpoint scheme rather than trusted from the
    env flag, so an ``https://`` endpoint is never contacted in plaintext just
    because ``GEOAICUBES_S3__USE_SSL`` was left at its default.
    """
    endpoint = str(s3.endpoint_url or "")
    use_ssl = endpoint.startswith("https://")
    return {
        "key": s3.access_key_id,
        "secret": s3.secret_access_key,
        "client_kwargs": {"endpoint_url": endpoint, "region_name": s3.region},
        "config_kwargs": {"s3": {"addressing_style": "path"}},
        "use_ssl": use_ssl,
        "default_cache_type": "none",
        "use_listings_cache": False,
        "skip_instance_cache": True,
    }
