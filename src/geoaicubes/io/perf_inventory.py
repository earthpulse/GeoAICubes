"""Performance-oriented Zarr store profile (notebook ``zarr_perf_inventory``)."""

from __future__ import annotations

import contextlib
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

from geoaicubes.api.schemas.inventory import (
    InventoryOnDisk,
    InventoryPerfWindows,
    InventoryPhysicalArray,
    InventoryProbeTimings,
    InventoryZarrRoot,
    StorePerformanceProfile,
)
from geoaicubes.config import StoreAccess
from geoaicubes.io.s3 import get_s3_filesystem


def _is_remote_target(target: str | Path) -> bool:
    return isinstance(target, str) and "://" in target


_TIME_DIMS = ("time", "t", "Time")
_BAND_DIMS = ("bands", "band", "Band")


def build_store_performance_profile(
    target: str | Path,
    ds: xr.Dataset,
    access: StoreAccess,
    *,
    probe_reads: bool = False,
    open_ms: float | None = None,
) -> StorePerformanceProfile:
    """Collect static layout plus optional read probes for one open dataset."""
    store_path = _resolve_local_dir(target, access)
    on_disk = _on_disk_summary(store_path) if store_path else None
    root_json = _load_zarr_root_json(target, access)
    zarr_root = _zarr_root_summary(root_json) if root_json else None
    physical = _physical_arrays(root_json) if root_json else []

    px_x, px_y = _pixel_size_m(ds)
    perf_windows = None
    if px_x:
        perf_windows = InventoryPerfWindows(
            px_256_side_m=256 * px_x,
            m640_square_px=round(640 / px_x),
        )

    primary = _primary_data_var(ds)

    probe: InventoryProbeTimings | None = None
    if probe_reads:
        probe = _probe_reads(ds, primary)

    return StorePerformanceProfile(
        on_disk=on_disk,
        zarr_root=zarr_root,
        pixel_size_m={"x": px_x, "y": px_y},
        perf_windows=perf_windows,
        primary_variable=primary,
        physical_arrays=physical,
        open_ms=open_ms,
        probe=probe,
    )


def _resolve_local_dir(target: str | Path, access: StoreAccess) -> Path | None:
    if access.mode == "filesystem":
        path = Path(target)
        return path if path.is_dir() else None
    return None


def _on_disk_summary(store: Path) -> InventoryOnDisk | None:
    if not store.is_dir():
        return None
    enc_bytes, nfiles = _on_disk_bytes(store)
    return InventoryOnDisk(
        encoded_bytes=enc_bytes,
        encoded_mib=round(enc_bytes / (1024**2), 2),
        file_count=nfiles,
    )


def _on_disk_bytes(store: Path) -> tuple[int, int]:
    total, nfiles = 0, 0
    for f in store.rglob("*"):
        if f.is_file():
            nfiles += 1
            total += f.stat().st_size
    return total, nfiles


def _load_zarr_root_json(
    target: str | Path, access: StoreAccess
) -> dict[str, Any] | None:
    if not _is_remote_target(target):
        path = Path(target)
        p = path / "zarr.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        zm = path / ".zmetadata"
        if zm.is_file():
            return {
                "_note": "Zarr v2-style store",
                ".zmetadata_bytes": zm.stat().st_size,
            }
        return None
    if access.mode != "s3":
        return None
    fs = get_s3_filesystem(access.s3)
    base = str(target).rstrip("/")
    zj = f"{base}/zarr.json"
    try:
        if not fs.exists(zj):
            return None
        with fs.open(zj, "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))
    except Exception:
        return None


def _zarr_root_summary(root: dict[str, Any]) -> InventoryZarrRoot:
    return InventoryZarrRoot(
        zarr_format=root.get("zarr_format"),
        consolidated=(root.get("consolidated_metadata") or {}).get("kind"),
        root_attrs_keys=sorted((root.get("attributes") or {}).keys()),
    )


def _physical_arrays(root: dict[str, Any]) -> list[InventoryPhysicalArray]:
    out: list[InventoryPhysicalArray] = []
    for name, phys in _arrays_from_zarr_json(root).items():
        if name == "spatial_ref" or not phys.get("shape"):
            continue
        out.append(
            InventoryPhysicalArray(
                name=name,
                shape=phys.get("shape"),
                dtype=_dtype_label(phys.get("dtype")),
                dims=phys.get("dims"),
                chunk_shape=phys.get("chunk_shape"),
                shard_inner_chunk_shape=phys.get("shard_inner_chunk_shape"),
                num_chunks=phys.get("num_chunks"),
                fill_value=phys.get("fill_value"),
                codec_names=phys.get("codec_names") or [],
                compression_detail=phys.get("compression_detail") or [],
                logical_bytes_per_inner_chunk=phys.get("logical_bytes_per_inner_chunk"),
            )
        )
    return out


def _arrays_from_zarr_json(root: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    cm = root.get("consolidated_metadata") or {}
    meta = cm.get("metadata") if cm.get("kind") == "inline" else None
    if not meta:
        return out
    for name, arr in meta.items():
        if not isinstance(arr, dict) or arr.get("node_type") != "array":
            continue
        grid = (arr.get("chunk_grid") or {}).get("configuration") or {}
        chunk_shape = grid.get("chunk_shape")
        codecs = arr.get("codecs") or []
        info: dict[str, Any] = {
            "shape": arr.get("shape"),
            "dtype": arr.get("data_type"),
            "dims": arr.get("dimension_names"),
            "chunk_shape": chunk_shape,
            "fill_value": arr.get("fill_value"),
            **_codec_summary(codecs),
        }
        if chunk_shape and arr.get("shape"):
            counts = _chunk_counts(arr["shape"], chunk_shape)
            nbytes = _dtype_nbytes(arr.get("data_type", "float32"))
            info["chunk_counts_per_dim"] = counts
            info["num_chunks"] = math.prod(counts)
            info["logical_bytes_per_array_chunk"] = math.prod(chunk_shape) * nbytes
            inner = info.get("shard_inner_chunk_shape")
            if inner:
                info["logical_bytes_per_inner_chunk"] = math.prod(inner) * nbytes
        out[name] = info
    return out


def _codec_summary(codecs: list[Any]) -> dict[str, Any]:
    names = [c.get("name") for c in codecs if isinstance(c, dict)]
    shard_inner = None
    compress: list[str] = []
    for c in codecs:
        if not isinstance(c, dict):
            continue
        if c.get("name") == "sharding_indexed":
            cfg = c.get("configuration") or {}
            shard_inner = cfg.get("chunk_shape")
            for inner in cfg.get("codecs") or []:
                if inner.get("name") == "blosc":
                    compress.append(f"blosc({inner.get('configuration', {})})")
                elif inner.get("name"):
                    compress.append(str(inner["name"]))
        elif c.get("name") == "blosc":
            compress.append(f"blosc({c.get('configuration', {})})")
        elif c.get("name") and c["name"] not in ("bytes",):
            compress.append(str(c["name"]))
    return {
        "codec_names": names,
        "shard_inner_chunk_shape": shard_inner,
        "compression_detail": compress,
    }


def _chunk_counts(shape: list[int], chunk_shape: list[int]) -> list[int]:
    return [math.ceil(s / c) for s, c in zip(shape, chunk_shape, strict=False)]


def _dtype_nbytes(dtype: Any) -> int:
    if isinstance(dtype, dict):
        cfg = dtype.get("configuration") or {}
        if "length_bytes" in cfg:
            return int(cfg["length_bytes"])
        return 1
    dtype_name = str(dtype) if dtype is not None else "float32"
    mapping = {
        "uint8": 1,
        "uint16": 2,
        "uint32": 4,
        "int32": 4,
        "int64": 8,
        "float32": 4,
        "float64": 8,
    }
    if dtype_name in mapping:
        return mapping[dtype_name]
    with contextlib.suppress(TypeError, ValueError):
        return int(np.dtype(dtype_name).itemsize)
    return 1


def _dtype_label(dtype: Any) -> str | None:
    if dtype is None:
        return None
    if isinstance(dtype, dict):
        return str(dtype.get("name") or dtype)
    return str(dtype)


def _pixel_size_m(ds: xr.Dataset) -> tuple[float | None, float | None]:
    if "spatial_ref" in ds:
        gt = ds["spatial_ref"].attrs.get("GeoTransform")
        if isinstance(gt, str):
            parts = gt.split()
            if len(parts) >= 6:
                return (abs(float(parts[1])), abs(float(parts[5])))
    if "transform" in ds.attrs:
        t = ds.attrs["transform"]
        if isinstance(t, (list, tuple)) and len(t) >= 5:
            return (abs(float(t[0])), abs(float(t[4])))
    return (None, None)


def _primary_data_var(ds: xr.Dataset) -> str:
    if not ds.data_vars:
        msg = "Dataset has no data variables"
        raise ValueError(msg)
    return max(ds.data_vars, key=lambda n: int(np.prod(ds[n].shape)))


def _nodata_var(da: xr.DataArray) -> Any:
    for key in ("_FillValue", "missing_value", "nodata"):
        if key in da.attrs:
            return da.attrs[key]
    return da.encoding.get("_FillValue")


def _scale_offset(da: xr.DataArray) -> tuple[Any, Any]:
    return da.attrs.get("scale_factor"), da.attrs.get("add_offset")


def inventory_variables_with_perf(ds: xr.Dataset) -> list:
    """Rich ``InventoryVariable`` rows (imported by ``io.inventory``)."""
    from geoaicubes.api.schemas.inventory import InventoryVariable

    return _variable_details(ds, InventoryVariable)


def _variable_details(ds: xr.Dataset, variable_cls: type) -> list:
    out: list = []
    for name in sorted(ds.data_vars):
        da = ds[name]
        xchunks = da.encoding.get("chunks")
        chunk_map = (
            {d: int(s) for d, s in zip(da.dims, xchunks, strict=False)}
            if xchunks
            else {}
        )
        scale, offset = _scale_offset(da)
        nodata = _nodata_var(da)
        norm_nodata = _normalize_nodata(nodata)
        out.append(
            variable_cls(
                name=name,
                dtype=str(da.dtype),
                shape=[int(s) for s in da.shape],
                logical_mib=round(da.nbytes / (1024**2), 2),
                encoding_chunks=chunk_map,
                nodata=norm_nodata,
                scale_factor=_float_or_none(scale),
                add_offset=_float_or_none(offset),
            )
        )
    return out


def _normalize_nodata(value: Any) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, (int, float, np.integer, np.floating)):
        return int(value) if isinstance(value, (int, np.integer)) else float(value)
    return None


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    with contextlib.suppress(TypeError, ValueError):
        return float(value)
    return None


def _probe_reads(ds: xr.Dataset, primary: str) -> InventoryProbeTimings:
    scalar_ms: float | None = None
    window_ms: float | None = None
    window_bytes: int | None = None

    if primary not in ds:
        return InventoryProbeTimings(
            first_scalar_read_ms=None,
            first_window_read_ms=None,
            first_window_logical_bytes=None,
        )

    da = ds[primary]
    indexers = dict.fromkeys(da.dims, 0)
    t0 = time.perf_counter()
    with contextlib.suppress(Exception):
        _ = float(da.isel(**indexers).values)
        scalar_ms = round((time.perf_counter() - t0) * 1000, 2)

    if (
        "y" in da.dims
        and "x" in da.dims
        and da.sizes.get("y", 0) >= 256
        and da.sizes.get("x", 0) >= 256
    ):
        sel: dict[str, Any] = {"y": slice(0, 256), "x": slice(0, 256)}
        for band_dim in _BAND_DIMS:
            if band_dim in da.dims:
                sel[band_dim] = 0
                break
        for time_dim in _TIME_DIMS:
            if time_dim in da.dims:
                sel[time_dim] = 0
                break
        t1 = time.perf_counter()
        with contextlib.suppress(Exception):
            win = da.isel(**sel)
            _ = win.compute()
            window_bytes = int(win.nbytes)
            window_ms = round((time.perf_counter() - t1) * 1000, 2)

    return InventoryProbeTimings(
        first_scalar_read_ms=scalar_ms,
        first_window_read_ms=window_ms,
        first_window_logical_bytes=window_bytes,
    )
