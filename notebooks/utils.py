"""Notebook helpers for exploring ICGC Zarr stores (not part of geoaicubes package)."""

from __future__ import annotations

import contextlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr

_AUX_EPSG = frozenset({9001, 9122, 8901, 7019, 6258, 1024, 6326})
_WKT_ALIASES = {
    "ETRS89 / UTM zone 31N": "EPSG:25831",
    "WGS 84 / UTM zone 31N": "EPSG:32631",
}


def _crs_from_ds(ds: xr.Dataset) -> str | None:
    if "spatial_ref" not in ds:
        root_attrs = ds.attrs.get("crs")
        if isinstance(root_attrs, str):
            codes = [
                int(m)
                for m in re.findall(r'AUTHORITY\["EPSG","(\d+)"\]', root_attrs)
                if int(m) not in _AUX_EPSG
            ]
            if codes:
                return f"EPSG:{codes[-1]}"
        return None
    attrs = ds["spatial_ref"].attrs
    for key in ("epsg_code", "EPSG", "crs", "grid_crs"):
        val = attrs.get(key)
        if val is not None and str(val).strip() and str(val) != "None":
            code = str(val).removeprefix("EPSG:")
            if code.isdigit():
                return f"EPSG:{code}"
    for key in ("crs_wkt", "spatial_ref", "crs"):
        wkt = attrs.get(key)
        if isinstance(wkt, str):
            for label, epsg in _WKT_ALIASES.items():
                if label in wkt:
                    return epsg
            codes = [
                int(m)
                for m in re.findall(r'AUTHORITY\["EPSG","(\d+)"\]', wkt)
                if int(m) not in _AUX_EPSG
            ]
            if codes:
                return f"EPSG:{codes[-1]}"
    return None


def _extent_xy(ds: xr.Dataset) -> tuple[float, float, float, float] | None:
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


def _time_summary(ds: xr.Dataset) -> dict[str, Any] | None:
    tname = next((d for d in ("time", "t", "Time") if d in ds.dims or d in ds.coords), None)
    if not tname or tname not in ds.coords:
        return None
    coord = ds.coords[tname]
    count = int(ds.sizes.get(tname, coord.size))
    series = pd.to_datetime(coord.values, errors="coerce")
    valid = series[~pd.isna(series)]
    out: dict[str, Any] = {"dim": tname, "count": count}
    if len(valid):
        out["start"] = pd.Timestamp(valid[0]).isoformat()
        out["end"] = pd.Timestamp(valid[-1]).isoformat()
    if count <= 48:
        out["values"] = [
            pd.Timestamp(v).isoformat() if pd.notna(v) else "NaT" for v in series
        ]
    return out


def _nodata_var(da: xr.DataArray) -> Any:
    for key in ("_FillValue", "missing_value", "nodata"):
        if key in da.attrs:
            return da.attrs[key]
    return da.encoding.get("_FillValue")


def _load_zarr_root_json(store: Path) -> dict[str, Any] | None:
    p = store / "zarr.json"
    if p.is_file():
        return json.loads(p.read_text())
    zm = store / ".zmetadata"
    if zm.is_file():
        return {"_note": "Zarr v2-style store", ".zmetadata_bytes": zm.stat().st_size}
    return None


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
    """Element size in bytes; supports Zarr v3 string dtypes as dict metadata."""
    if isinstance(dtype, dict):
        cfg = dtype.get("configuration") or {}
        if "length_bytes" in cfg:
            return int(cfg["length_bytes"])
        name = str(dtype.get("name", ""))
        if name in {"fixed_length_utf32", "variable_length_utf8", "fixed_length_utf8"}:
            return int(cfg.get("length_bytes", 1))
        return 1
    dtype_name = str(dtype) if dtype is not None else "float32"
    mapping = {
        "uint8": 1,
        "int8": 1,
        "uint16": 2,
        "int16": 2,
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


def _on_disk_bytes(store: Path) -> tuple[int, int]:
    total, nfiles = 0, 0
    for f in store.rglob("*"):
        if f.is_file():
            nfiles += 1
            total += f.stat().st_size
    return total, nfiles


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
            if info.get("shard_inner_chunk_shape"):
                inner = info["shard_inner_chunk_shape"]
                info["logical_bytes_per_inner_chunk"] = math.prod(inner) * nbytes
        out[name] = info
    return out


def _primary_data_var(ds: xr.Dataset) -> str:
    if not ds.data_vars:
        msg = "Dataset has no data variables"
        raise ValueError(msg)
    return max(ds.data_vars, key=lambda n: int(np.prod(ds[n].shape)))


def _scale_offset(da: xr.DataArray) -> tuple[Any, Any]:
    return da.attrs.get("scale_factor"), da.attrs.get("add_offset")


def _display_df(df: pd.DataFrame) -> None:
    try:
        from IPython.display import display

        display(df)
    except ImportError:
        print(df.to_string())


def flatten_zarr_dict(zarr_dict: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Turn nested ``zarr_dict`` keys into ``(label, path)`` pairs."""
    out: list[tuple[str, str]] = []
    for key, val in zarr_dict.items():
        label = f"{prefix}{key}" if not prefix else f"{prefix} {key}"
        if isinstance(val, dict):
            out.extend(flatten_zarr_dict(val, prefix=label))
        elif isinstance(val, str):
            out.append((label, val))
    return out


def zarr_perf_inventory(
    store: str | Path,
    *,
    label: str | None = None,
    open_dataset: bool = True,
    first_read: bool = True,
    verbose: bool = True,
    report_json_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Print and return a performance-oriented inventory for a local Zarr store.

    Combines xarray (logical grid) with ``zarr.json`` (codecs, sharding, fill).

    If ``report_json_path`` is set, the report is also written there as indented JSON
    (``default=str`` for non-JSON-native values).
    """
    store_path = Path(store).resolve()
    label = label or store_path.name
    report: dict[str, Any] = {"store": str(store_path), "label": label}

    if store_path.is_dir():
        enc_bytes, nfiles = _on_disk_bytes(store_path)
        report["on_disk"] = {
            "encoded_bytes": enc_bytes,
            "encoded_mib": round(enc_bytes / (1024**2), 2),
            "file_count": nfiles,
        }

    root_json = _load_zarr_root_json(store_path)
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
        try:
            ds = xr.open_zarr(store_path, consolidated=True)
        except Exception:
            ds = xr.open_zarr(store_path, consolidated=False)
        report["open_ms"] = round((time.perf_counter() - t0) * 1000, 2)

        px_x, px_y = _pixel_size_m(ds)
        crs = _crs_from_ds(ds)
        extent = _extent_xy(ds)
        primary = _primary_data_var(ds)

        report["logical"] = {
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
            "time": _time_summary(ds),
        }

        if px_x:
            report["logical"]["perf_windows"] = {
                "256_px_side_m": 256 * px_x,
                "640_m_square_px": int(round(640 / px_x)),
            }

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
            da = ds[primary]
            indexers = {d: 0 for d in da.dims}
            t1 = time.perf_counter()
            _ = float(da.isel(**indexers).values)
            report["first_scalar_read_ms"] = round((time.perf_counter() - t1) * 1000, 2)

            if (
                "y" in da.dims
                and "x" in da.dims
                and da.sizes.get("y", 0) >= 256
                and da.sizes.get("x", 0) >= 256
            ):
                sel: dict[str, Any] = {"y": slice(0, 256), "x": slice(0, 256)}
                for band_dim in ("bands", "band", "Band"):
                    if band_dim in da.dims:
                        sel[band_dim] = 0
                        break
                if "time" in da.dims:
                    sel["time"] = 0
                t2 = time.perf_counter()
                win = da.isel(**sel)
                _ = win.compute()
                nbytes = int(win.nbytes)
                report["first_window_read"] = {
                    "selection": sel,
                    "logical_bytes": nbytes,
                    "ms": round((time.perf_counter() - t2) * 1000, 2),
                }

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


def _print_inventory_summary(report: dict[str, Any]) -> None:
    label = report.get("label", "?")
    print(f"\n=== {label} ===\n")
    on_disk = report.get("on_disk")
    if on_disk:
        print(
            f"On disk: {on_disk['encoded_mib']} MiB, {on_disk['file_count']} files"
        )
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
                f"First 256×256 window: {first_win['logical_bytes'] / 1e6:.3f} MB "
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


def write_updated_report_md(
    report_paths: list[Path],
    *,
    out_path: Path,
    title: str = "Derived GeoDataCube Zarr inventory",
    intro: str | None = None,
) -> Path:
    """Synthesize ``REPORT_UPDATED.md`` from ``zarr_perf_inventory`` JSON files."""
    rows: list[dict[str, Any]] = []
    for path in sorted(report_paths):
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        logical = data.get("logical") or {}
        on_disk = data.get("on_disk") or {}
        vars_ = data.get("variables") or []
        primary = logical.get("primary_variable") or (vars_[0]["name"] if vars_ else "?")
        primary_info = next((v for v in vars_ if v["name"] == primary), vars_[0] if vars_ else {})
        time_info = logical.get("time")
        px = logical.get("pixel_size_m") or {}
        res = px.get("x") or px.get("y")
        rows.append(
            {
                "label": data.get("label", path.stem),
                "store": Path(data.get("store", "")).name,
                "crs": logical.get("crs"),
                "res_m": res,
                "dims": logical.get("dims"),
                "time_steps": time_info.get("count") if time_info else None,
                "encoded_mib": on_disk.get("encoded_mib"),
                "files": on_disk.get("file_count"),
                "primary": primary,
                "primary_dtype": primary_info.get("dtype"),
                "open_ms": data.get("open_ms"),
            }
        )

    lines = [
        f"# {title}",
        "",
        intro
        or (
            "**Sources:** derived stores under `data/updated/`, built by "
            "`scripts/build_data_updates.py`. JSON: "
            "`notebooks/reports_updated/*.json`."
        ),
        "",
        "| Label | Store | CRS | Res (m) | Dims | Time | On disk (MiB) | Files | Open (ms) |",
        "|-------|-------|-----|---------|------|------|---------------|-------|-----------|",
    ]
    for r in rows:
        dims = r["dims"]
        dims_s = " × ".join(f"{k}={v}" for k, v in dims.items()) if dims else "—"
        time_s = str(r["time_steps"]) if r["time_steps"] is not None else "—"
        lines.append(
            f"| {r['label']} | `{r['store']}` | {r['crs'] or '—'} | "
            f"{r['res_m'] or '—'} | {dims_s} | {time_s} | "
            f"{r['encoded_mib'] or '—'} | {r['files'] or '—'} | {r['open_ms'] or '—'} |"
        )
    lines.extend(
        [
            "",
            "## Per-store JSON",
            "",
        ]
    )
    for path in sorted(report_paths):
        if path.is_file():
            lines.append(f"- [{path.name}]({path.as_posix()})")
    lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path

