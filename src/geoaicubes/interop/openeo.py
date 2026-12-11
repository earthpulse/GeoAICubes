"""Generic local openEO load + NetCDF bridge (optional ``notebooks`` extra)."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from geoaicubes.interop.export import export_openeo_netcdf
from geoaicubes.interop.subset import CubeSubset

try:
    import openeo
except ImportError as exc:
    _OPENEO_IMPORT_ERROR = exc
else:
    _OPENEO_IMPORT_ERROR = None


def _require_openeo() -> None:
    if _OPENEO_IMPORT_ERROR is not None:
        msg = (
            "openEO is not installed. Install project extras: "
            "`uv sync --extra notebooks`."
        )
        raise ImportError(msg) from _OPENEO_IMPORT_ERROR


def result_to_numpy(result: Any, *, keep_time: bool = False) -> np.ndarray:
    """Normalize ``execute()`` output to numpy."""
    arr = np.asarray(result.values if hasattr(result, "values") else result)
    if keep_time:
        if arr.ndim > 3:
            arr = arr[0]
        return arr
    while arr.ndim > 2:
        arr = arr[0]
    return arr


def temporal_dimension_name(cube: Any) -> str:
    metadata = getattr(cube, "metadata", None)
    if metadata is not None and metadata.has_temporal_dimension():
        return metadata.temporal_dimension.name
    names = metadata.dimension_names() if metadata is not None else None
    if names:
        for candidate in ("t", "time", "temporal"):
            if candidate in names:
                return candidate
    return "t"


def reduce_dimension(cube: Any, dimension: str, reducer: str) -> Any:
    return cube.reduce_dimension(dimension=dimension, reducer=reducer)


def load_stac_datacube(
    connection: Any,
    *,
    stac_url: str,
    subset: CubeSubset,
    bands: Sequence[str],
) -> Any:
    _require_openeo()
    return connection.load_stac(
        url=stac_url,
        spatial_extent=subset.spatial_extent,
        temporal_extent=subset.as_list(),
        bands=list(bands),
    )


def load_collection_datacube(
    connection: Any,
    collection_id: str | Path,
    *,
    subset: CubeSubset,
    bands: Sequence[str],
) -> Any:
    _require_openeo()
    return connection.load_collection(
        str(collection_id),
        spatial_extent=subset.spatial_extent,
        temporal_extent=subset.as_list(),
        bands=list(bands),
    )


@dataclass(frozen=True)
class LocalLoadResult:
    """Loaded datacube before downstream process graph nodes."""

    cube: Any
    mode: str
    load_stac_error: Exception | None = None
    bridge_path: Path | None = None


def load_datacube_with_netcdf_bridge(
    connection: Any,
    *,
    stac_item_url: str | Path,
    zarr_store: str | Path,
    subset: CubeSubset,
    bands: Sequence[str],
    stac_asset_key: str | None = None,
    export_dir: Path | None = None,
    export_filename: str = "openeo_subset.nc",
) -> LocalLoadResult:
    """Try ``load_stac`` on a static Item; fall back to exported CF-NetCDF + ``load_collection``."""
    _require_openeo()
    stac_url = str(stac_item_url)
    try:
        cube = load_stac_datacube(
            connection, stac_url=stac_url, subset=subset, bands=bands
        )
        return LocalLoadResult(cube=cube, mode="load_stac(item)")
    except Exception as exc:
        nc_path = export_openeo_netcdf(
            zarr_store,
            subset,
            bands,
            asset_key=stac_asset_key,
            out_dir=export_dir,
            filename=export_filename,
        )
        cube = load_collection_datacube(
            connection, nc_path, subset=subset, bands=bands
        )
        return LocalLoadResult(
            cube=cube,
            mode="load_collection(netcdf bridge)",
            load_stac_error=exc,
            bridge_path=nc_path,
        )


def save_process_graph(cube: Any, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cube.flat_graph(), indent=2))
    return path


def interop_remote_enabled(env_var: str = "GEOAICUBES_INTEROP__RUN_REMOTE") -> bool:
    raw = os.environ.get(env_var, "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def connect_backend(
    url: str,
    *,
    authenticate_oidc: bool = False,
) -> Any:
    _require_openeo()
    connection = openeo.connect(url)
    if authenticate_oidc:
        connection = connection.authenticate_oidc()
    return connection


@dataclass(frozen=True)
class RemoteDownloadResult:
    output_path: Path | None
    error: Exception | None


def download_datacube(cube: Any, output_path: Path) -> RemoteDownloadResult:
    _require_openeo()
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cube.download(output_path.as_posix())
        return RemoteDownloadResult(output_path=output_path, error=None)
    except Exception as exc:
        return RemoteDownloadResult(output_path=None, error=exc)