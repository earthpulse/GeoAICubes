"""Open GeoAICubes Zarr stores (local disk or object storage).

``load_cube`` is the primary library entry point for notebooks, the API, and
scripts: resolve the store from ``GEOAICUBES_*`` config and return an xarray
Dataset. Backend is ``filesystem`` or ``s3`` via ``GEOAICUBES_DISCOVERY_MODE``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import xarray as xr

from geoaicubes.config import DiscoveryMode, StoreAccess, get_store_access_from_env
from geoaicubes.io.s3 import zarr_mapper_for_uri


def list_cubes(
    *,
    access: StoreAccess | None = None,
    mode: DiscoveryMode | None = None,
) -> list[str]:
    """Sorted ``*.zarr`` store ids under the configured local root or S3 prefix.

    Cheap listing only (directory / object LIST) — does not open stores.
    """
    from geoaicubes.io.inventory import discover_store_ids

    cfg = access or get_store_access_from_env(mode)
    return discover_store_ids(cfg)


def cube_target(
    store_id: str,
    *,
    access: StoreAccess | None = None,
    mode: DiscoveryMode | None = None,
) -> str | Path:
    """Resolve a store name without opening its metadata or checking existence.

    An explicit access object takes precedence over mode. Pass the same
    object to list_cubes and load_cube when working across two layouts.
    Returns a local Path or an S3 URI without embedded credentials.
    """
    cfg = access or get_store_access_from_env(mode)
    return cfg.store_open_target(store_id)


def load_cube(
    store_id: str,
    *,
    access: StoreAccess | None = None,
    mode: DiscoveryMode | None = None,
    consolidated: bool = True,
    chunks: Any = None,
) -> xr.Dataset:
    """Open a demo Zarr store as an xarray Dataset (local or S3).

    Parameters
    ----------
    store_id
        Store directory name, e.g. ``Geodatacube_orto_2024_2025.zarr``.
    access
        Explicit ``StoreAccess``; default is ``get_store_access_from_env(mode)``.
    mode
        Pin ``filesystem`` or ``s3`` when *access* is omitted (overrides env).
    consolidated
        Passed to ``xr.open_zarr``.
    chunks
        Use None for backend indexing without Dask or {} for Dask arrays
        with storage-preferred chunks.

    Returns
    -------
    xr.Dataset
        A dataset backed by the selected store. Use a context manager and
        load bounded selections before leaving it.

    Raises
    ------
    StorageConfigError
        If required storage settings are unavailable. Backend and metadata
        errors propagate from Xarray and the selected filesystem.
    """
    cfg = access or get_store_access_from_env(mode)
    target = cfg.store_open_target(store_id)
    if cfg.mode == "s3":
        mapper = zarr_mapper_for_uri(str(target), cfg.s3)
        return xr.open_zarr(mapper, consolidated=consolidated, chunks=chunks)
    return xr.open_zarr(Path(target), consolidated=consolidated, chunks=chunks)
