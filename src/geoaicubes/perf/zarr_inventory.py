"""Notebook-style performance inventory for one Zarr store.

Returns pixel size, reference windows, outer chunk / shard-inner shapes, codecs,
and optional first-read timings. Prefer this over the API Pydantic profile when
you want a plain ``dict`` (reports, notebooks).

Backend: local directory path, or a configured store id (``filesystem`` / ``s3``).
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

import pandas as pd
import xarray as xr

from geoaicubes.config import DiscoveryMode, StoreAccess, get_store_access_from_env
from geoaicubes.io.cube import cube_target, load_cube
from geoaicubes.io.inventory import (
    compute_extent,
    extract_crs,
    extract_time,
)
from geoaicubes.io.perf_inventory import (
    _arrays_from_zarr_json,
    _load_zarr_root_json,
    _nodata_var,
    _on_disk_bytes,
    _pixel_size_m,
    _primary_data_var,
    _scale_offset,
)


def zarr_perf_inventory(
    store: str | Path,
    *,
    label: str | None = None,
    access: StoreAccess | None = None,
    mode: DiscoveryMode | None = None,
    open_dataset: bool = True,
    first_read: bool = True,
    verbose: bool = True,
    report_json_path: str | Path | None = None,
) -> dict[str, Any]:
    """Print and return a performance-oriented inventory for a Zarr store.

    Parameters
    ----------
    store
        Local ``*.zarr`` directory, or a store id under configured discovery
        (e.g. ``Geodatacube_orto_2024_2025.zarr``) when *access* / *mode* / env
        points at that tree.
    access, mode
        Optional backend pin (same semantics as :func:`geoaicubes.load_cube`).
    open_dataset
        Open with xarray for CRS, extent, variables, and optional read probes.
    first_read
        Time a scalar and a 256x256 window on the primary variable.
    verbose
        Print a human summary (tables in notebooks).
    report_json_path
        If set, write the report JSON there (``default=str``).
    """
    resolved = _resolve_store(store, access=access, mode=mode)
    label = label or resolved["label"]
    report: dict[str, Any] = {
        "store": resolved["store_repr"],
        "label": label,
        "mode": resolved["mode"],
    }

    local_dir = resolved.get("local_dir")
    if local_dir is not None and local_dir.is_dir():
        enc_bytes, nfiles = _on_disk_bytes(local_dir)
        report["on_disk"] = {
            "encoded_bytes": enc_bytes,
            "encoded_mib": round(enc_bytes / (1024**2), 2),
            "file_count": nfiles,
        }

    root_json = _load_zarr_root_json(resolved["target"], resolved["access"])
    if root_json:
        report["zarr_root"] = {
            "zarr_format": root_json.get("zarr_format"),
            "consolidated": (root_json.get("consolidated_metadata") or {}).get("kind"),
            "root_attrs_keys": sorted((root_json.get("attributes") or {}).keys()),
        }
        report["arrays_physical"] = _arrays_from_zarr_json(root_json)

    ds: xr.Dataset | None = None
    if open_dataset:
        t0 = time.perf_counter()
        ds = _open_dataset(resolved)
        report["open_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        try:
            _fill_logical(report, ds, first_read=first_read)
        finally:
            with contextlib.suppress(Exception):
                ds.close()

    if verbose:
        _print_inventory_summary(report)

    if report_json_path is not None:
        out_path = Path(report_json_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, indent=2, default=str),
            encoding="utf-8",
        )
        if verbose:
            print(f"Wrote report JSON: {out_path}")

    return report


def _resolve_store(
    store: str | Path,
    *,
    access: StoreAccess | None,
    mode: DiscoveryMode | None,
) -> dict[str, Any]:
    path = Path(store)
    if path.is_dir():
        # Path-only inventory must not require GEOAICUBES_S3__PREFIX.
        if access is None:
            from geoaicubes.config import LocalDataSettings, S3Settings

            cfg = StoreAccess(
                mode="filesystem",
                local=LocalDataSettings.at(path.parent),
                s3=S3Settings(prefix="_unused"),
            )
        else:
            cfg = access
        return {
            "mode": "filesystem",
            "access": cfg,
            "target": path.resolve(),
            "local_dir": path.resolve(),
            "store_repr": str(path.resolve()),
            "label": path.name,
            "store_id": path.name,
            "open_via": "path",
        }

    cfg = access or get_store_access_from_env(mode)
    store_id = path.name if str(store).endswith(".zarr") else str(store)
    if not store_id.endswith(".zarr"):
        store_id = f"{store_id}.zarr"
    target = cube_target(store_id, access=cfg)
    local_dir = Path(target) if cfg.mode == "filesystem" else None
    return {
        "mode": cfg.mode,
        "access": cfg,
        "target": target,
        "local_dir": (
            local_dir if local_dir is not None and local_dir.is_dir() else None
        ),
        "store_repr": str(target),
        "label": store_id,
        "store_id": store_id,
        "open_via": "store_id",
    }


def _open_dataset(resolved: dict[str, Any]) -> xr.Dataset:
    if resolved["open_via"] == "path":
        store_path = Path(resolved["target"])
        try:
            return xr.open_zarr(store_path, consolidated=True)
        except Exception:
            return xr.open_zarr(store_path, consolidated=False)
    return load_cube(resolved["store_id"], access=resolved["access"])


def _fill_logical(report: dict[str, Any], ds: xr.Dataset, *, first_read: bool) -> None:
    px_x, px_y = _pixel_size_m(ds)
    crs = extract_crs(ds)
    extent_model = compute_extent(ds, crs)
    extent = list(extent_model.bbox) if extent_model else _extent_xy_tuple(ds)
    primary = _primary_data_var(ds)
    time_info = extract_time(ds)

    logical: dict[str, Any] = {
        "crs": crs,
        "extent_xy": extent,
        "pixel_size_m": {"x": px_x, "y": px_y},
        "dims": dict(ds.sizes),
        "coords": {c: str(ds.coords[c].dtype) for c in ds.coords},
        "dataset_attrs": {
            k: ds.attrs.get(k)
            for k in ("bounds", "transform", "width", "height", "count", "dtype")
        },
        "primary_variable": primary,
        "time": time_info.model_dump() if time_info else None,
    }
    if px_x:
        logical["perf_windows"] = {
            "256_px_side_m": 256 * px_x,
            "640_m_square_px": round(640 / px_x),
        }
    report["logical"] = logical

    vars_info: list[dict[str, Any]] = []
    for name in sorted(ds.data_vars):
        da = ds[name]
        xchunks = da.encoding.get("chunks")
        chunk_map = (
            {d: int(s) for d, s in zip(da.dims, xchunks, strict=False)}
            if xchunks
            else {}
        )
        scale, offset = _scale_offset(da)
        vars_info.append(
            {
                "name": name,
                "dims": da.dims,
                "dtype": str(da.dtype),
                "shape": list(da.shape),
                "logical_mib": round(da.nbytes / (1024**2), 2),
                "xarray_encoding_chunks": chunk_map,
                "attrs_nodata": _nodata_var(da),
                "scale_factor": scale,
                "add_offset": offset,
                "attrs_sample_keys": sorted(da.attrs.keys())[:20],
            }
        )
    report["variables"] = vars_info

    if first_read and primary in ds:
        _probe_first_reads(report, ds[primary])


def _extent_xy_tuple(ds: xr.Dataset) -> tuple[float, float, float, float] | None:
    """Fallback extent when CRS is missing (notebook-compatible)."""
    xn = next((c for c in ("x", "X", "lon", "longitude") if c in ds.coords), None)
    yn = next((c for c in ("y", "Y", "lat", "latitude") if c in ds.coords), None)
    if not xn or not yn:
        return None
    x, y = ds.coords[xn], ds.coords[yn]
    if x.size == 0 or y.size == 0:
        return None
    xmin, xmax = float(x.min()), float(x.max())
    ymin, ymax = float(y.min()), float(y.max())
    return (min(xmin, xmax), min(ymin, ymax), max(xmin, xmax), max(ymin, ymax))


def _probe_first_reads(report: dict[str, Any], da: xr.DataArray) -> None:
    indexers = dict.fromkeys(da.dims, 0)
    t1 = time.perf_counter()
    with contextlib.suppress(Exception):
        _ = float(da.isel(**indexers).values)
        report["first_scalar_read_ms"] = round((time.perf_counter() - t1) * 1000, 2)

    if (
        "y" not in da.dims
        or "x" not in da.dims
        or da.sizes.get("y", 0) < 256
        or da.sizes.get("x", 0) < 256
    ):
        return
    sel: dict[str, Any] = {"y": slice(0, 256), "x": slice(0, 256)}
    for band_dim in ("bands", "band", "Band"):
        if band_dim in da.dims:
            sel[band_dim] = 0
            break
    for time_dim in ("time", "t", "Time"):
        if time_dim in da.dims:
            sel[time_dim] = 0
            break
    t2 = time.perf_counter()
    with contextlib.suppress(Exception):
        win = da.isel(**sel)
        _ = win.compute()
        report["first_window_read"] = {
            "selection": sel,
            "logical_bytes": int(win.nbytes),
            "ms": round((time.perf_counter() - t2) * 1000, 2),
        }


def _display_df(df: pd.DataFrame) -> None:
    try:
        from IPython.display import display

        display(df)
    except ImportError:
        print(df.to_string())


def _print_inventory_summary(report: dict[str, Any]) -> None:
    label = report.get("label", "?")
    print(f"\n=== {label} ===\n")
    on_disk = report.get("on_disk")
    if on_disk:
        print(f"On disk: {on_disk['encoded_mib']} MiB, {on_disk['file_count']} files")
    zarr_root = report.get("zarr_root")
    if zarr_root:
        print(
            f"Zarr format: {zarr_root.get('zarr_format')} | "
            f"consolidated: {zarr_root.get('consolidated')}"
        )
    logical = report.get("logical")
    if logical:
        print(f"CRS: {logical.get('crs')} | extent: {logical.get('extent_xy')}")
        print(f"Pixel size (m): {logical.get('pixel_size_m')}")
        time_info = logical.get("time")
        if time_info:
            print(
                f"Time: {time_info.get('count')} steps "
                f"({time_info.get('start')} … {time_info.get('end')})"
            )
        perf_windows = logical.get("perf_windows")
        if perf_windows:
            print(f"Perf ref windows: {perf_windows}")
        if "open_ms" in report:
            print(
                f"Open: {report['open_ms']} ms | "
                f"first scalar read: {report.get('first_scalar_read_ms')} ms"
            )
        first_win = report.get("first_window_read")
        if first_win:
            print(
                f"First 256x256 window: {first_win['logical_bytes'] / 1e6:.3f} MB "
                f"logical, {first_win['ms']} ms"
            )

    arrays_physical = report.get("arrays_physical") or {}
    rows = []
    for aname, phys in arrays_physical.items():
        if aname == "spatial_ref" or not phys.get("shape"):
            continue
        rows.append(
            {
                "array": aname,
                "shape": tuple(phys["shape"]),
                "dtype": phys["dtype"],
                "chunk_shape": tuple(phys["chunk_shape"])
                if phys.get("chunk_shape")
                else None,
                "shard_inner": tuple(phys["shard_inner_chunk_shape"])
                if phys.get("shard_inner_chunk_shape")
                else None,
                "num_chunks": phys.get("num_chunks"),
                "fill": phys.get("fill_value"),
                "codecs": ", ".join(phys.get("codec_names") or []),
            }
        )
    if rows:
        print("\nPhysical layout (from zarr.json):")
        _display_df(pd.DataFrame(rows))

    variables = report.get("variables")
    if variables:
        print("\nData variables (xarray):")
        _display_df(
            pd.DataFrame(
                [
                    {
                        "name": v["name"],
                        "dims": v["dims"],
                        "dtype": v["dtype"],
                        "logical_mib": v["logical_mib"],
                        "encoding_chunks": v["xarray_encoding_chunks"],
                        "nodata_attr": v["attrs_nodata"],
                        "scale/offset": (v["scale_factor"], v["add_offset"]),
                    }
                    for v in variables
                ]
            )
        )
