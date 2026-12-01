"""Discover and introspect GeoDataCube Zarr stores (Step 1 I2)."""

from __future__ import annotations

import contextlib
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
import xarray as xr

from geoaicubes.api.schemas.inventory import (
    InventoryExtent,
    InventoryLevel,
    InventoryTime,
    InventoryVariable,
    ZarrInventoryList,
    ZarrStoreInventory,
)
from geoaicubes.config import StoreAccess, get_store_access_from_env
from geoaicubes.io.inventory_cache import get_inventory_cache
from geoaicubes.io.perf_inventory import (
    build_store_performance_profile,
    inventory_variables_with_perf,
)
from geoaicubes.io.render import (
    encode_query_pairs,
    infer_store_render_capabilities,
    titiler_query_from_defaults,
)
from geoaicubes.io.s3 import get_s3_filesystem, zarr_mapper_for_uri

logger = logging.getLogger(__name__)

EPSG_AUTHORITY = re.compile(r'AUTHORITY\["EPSG","(\d+)"\]', re.IGNORECASE)
# WKT auxiliary codes (units, ellipsoid, etc.) — not CRS identifiers
_AUXILIARY_EPSG = frozenset({9001, 9122, 8901, 7019, 6258, 1024, 6326})
_WKT_CRS_ALIASES = {
    "ETRS89 / UTM zone 31N": "EPSG:25831",
    "WGS 84 / UTM zone 31N": "EPSG:32631",
}
SPATIAL_DIMS = frozenset({"x", "y", "X", "Y", "lon", "lat", "longitude", "latitude"})
TIME_VALUES_MAX = 48
TILE_MATRIX_SET = "WebMercatorQuad"
TILE_URL_PREFIX = "/tiles/zarr"


def list_zarr_inventory(
    access: StoreAccess | None = None,
    *,
    probe_reads: bool = False,
    use_cache: bool = True,
) -> ZarrInventoryList:
    """Enumerate every store, with a validated cache in front of the expensive part.

    ``use_cache=False`` forces a rebuild (benchmarks, ``make inventory-export``).
    See :mod:`geoaicubes.io.inventory_cache` for why the cache is validated rather
    than merely time-expired: picking up new or rebuilt stores is a requirement.
    """
    cfg = access or get_store_access_from_env()
    store_ids = discover_store_ids(cfg)

    def build(ids: list[str]) -> ZarrInventoryList:
        return ZarrInventoryList(
            stores=[introspect_store(sid, cfg, probe_reads=probe_reads) for sid in ids],
            count=len(ids),
        )

    if not use_cache or not inventory_cache_enabled():
        return build(store_ids)

    inventory, _from_cache = get_inventory_cache().get_or_build(
        cfg, store_ids=store_ids, build=build, probe_reads=probe_reads
    )
    return inventory


def inventory_cache_enabled() -> bool:
    from geoaicubes.io.inventory_cache import cache_enabled_from_env

    return cache_enabled_from_env()


def discover_store_ids(access: StoreAccess) -> list[str]:
    if access.mode == "s3":
        return _discover_s3(access)
    return _discover_filesystem(access)


def _discover_filesystem(access: StoreAccess) -> list[str]:
    assert access.local is not None
    root = access.local.local_zarr_root()
    if not root.is_dir():
        logger.warning("Zarr root missing: %s", root)
        return []
    ids = sorted(
        p.name for p in root.iterdir() if p.is_dir() and p.name.endswith(".zarr")
    )
    return ids


def _discover_s3(access: StoreAccess) -> list[str]:
    fs = get_s3_filesystem(access.s3)
    base = access.s3.listing_prefix()
    try:
        names = fs.ls(base, detail=False)
    except FileNotFoundError:
        logger.warning("S3 prefix missing: %s", base)
        return []
    ids: list[str] = []
    for name in names:
        leaf = name.rstrip("/").split("/")[-1]
        if leaf.endswith(".zarr"):
            ids.append(leaf)
    return sorted(ids)


def introspect_store(
    store_id: str,
    access: StoreAccess,
    *,
    probe_reads: bool = False,
) -> ZarrStoreInventory:
    uri = access.store_s3_uri(store_id)
    path = (
        uri if access.mode == "s3" else access.local.store_host_path(store_id)  # type: ignore[union-attr]
    )
    try:
        target = access.store_open_target(store_id)
        t0 = time.perf_counter()
        ds = _open_dataset(access, store_id)
        open_ms = round((time.perf_counter() - t0) * 1000, 2)
        try:
            return _build_ok_inventory(
                store_id,
                uri,
                path,
                ds,
                access,
                target=target,
                open_ms=open_ms,
                probe_reads=probe_reads,
            )
        finally:
            with contextlib.suppress(Exception):
                ds.close()
    except Exception as exc:
        logger.exception("Inventory failed for %s", store_id)
        return _error_inventory(store_id, uri, path, str(exc))


def _open_dataset(access: StoreAccess, store_id: str) -> xr.Dataset:
    target = access.store_open_target(store_id)
    if access.mode == "s3":
        assert isinstance(target, str)
        mapper = zarr_mapper_for_uri(target, access.s3)
        return xr.open_zarr(mapper, consolidated=True)
    path = Path(target)
    return xr.open_zarr(path, consolidated=True)


def open_dataset_for_tests(access: StoreAccess, store_id: str) -> xr.Dataset:
    """Open a demo Zarr store on disk or S3 (tests and notebooks)."""
    return _open_dataset(access, store_id)


def _build_ok_inventory(
    store_id: str,
    uri: str,
    path: str,
    ds: xr.Dataset,
    access: StoreAccess,
    *,
    target: str | Path,
    open_ms: float,
    probe_reads: bool,
) -> ZarrStoreInventory:
    dims = _dataset_dims(ds)
    variables = inventory_variables_with_perf(ds)
    crs = extract_crs(ds)
    extent = compute_extent(ds, crs)
    time_info = extract_time(ds)
    nodata = {v.name: _var_nodata(ds, v.name) for v in variables}
    chunks = {v.name: _var_chunks(ds, v.name) for v in variables}
    render_capabilities = infer_store_render_capabilities(ds, time_info)
    tile_url_template = _tile_templates(
        store_id, ds, uri, path, time_info, access, crs, render_capabilities
    )
    performance = build_store_performance_profile(
        target,
        ds,
        access,
        probe_reads=probe_reads,
        open_ms=open_ms,
    )
    return ZarrStoreInventory(
        id=store_id,
        uri=uri,
        path=path,
        status="ok",
        error=None,
        dims=dims,
        variables=variables,
        crs=crs,
        extent=extent,
        time=time_info,
        nodata=nodata,
        chunks=chunks,
        tile_url_template=tile_url_template,
        render_capabilities=render_capabilities,
        levels=[InventoryLevel(**lv) for lv in _store_levels(store_id, access)],
        performance=performance,
    )


def _error_inventory(
    store_id: str,
    uri: str,
    path: str,
    message: str,
) -> ZarrStoreInventory:
    return ZarrStoreInventory(
        id=store_id,
        uri=uri,
        path=path,
        status="error",
        error=message,
        dims=[],
        variables=[],
        crs=None,
        extent=None,
        time=None,
        nodata={},
        chunks={},
        tile_url_template={},
        render_capabilities={},
    )


def _dataset_dims(ds: xr.Dataset) -> list[str]:
    if ds.data_vars:
        primary = max(ds.data_vars, key=lambda n: int(np.prod(ds[n].shape)))
        return list(ds[primary].dims)
    return list(ds.dims)


def _inventory_variables(ds: xr.Dataset) -> list[InventoryVariable]:
    out: list[InventoryVariable] = []
    for name in sorted(ds.data_vars):
        da = ds[name]
        out.append(
            InventoryVariable(
                name=name,
                dtype=str(da.dtype),
                shape=[int(s) for s in da.shape],
            )
        )
    return out


def extract_crs(ds: xr.Dataset) -> str | None:
    if "spatial_ref" in ds:
        attrs = ds["spatial_ref"].attrs
        for key in ("epsg_code", "EPSG", "crs", "grid_crs"):
            val = attrs.get(key)
            if val is not None and str(val).strip():
                code = str(val).removeprefix("EPSG:")
                if code.isdigit():
                    return f"EPSG:{code}"
        for key in ("crs_wkt", "spatial_ref", "crs"):
            wkt = attrs.get(key)
            if isinstance(wkt, str):
                parsed = _crs_from_wkt(wkt)
                if parsed:
                    return parsed
    return None


def _crs_from_wkt(wkt: str) -> str | None:
    """EPSG code from a WKT string, or ``None`` when it names no usable CRS.

    An engineering CRS (``LOCAL_CS``) has a name but no datum or ellipsoid, so PROJ
    cannot transform to or from it. Its label often *looks* like a real CRS - the demo
    ``nDSM`` store says "ETRS89 / UTM zone 31N" - so matching on the label alone
    reports a CRS the data cannot actually be reprojected from, which is worse than
    reporting nothing.
    """
    if wkt.strip().upper().startswith(("LOCAL_CS", "ENGCRS", "ENGINEERINGCRS")):
        return None
    for label, epsg in _WKT_CRS_ALIASES.items():
        if label in wkt:
            return epsg
    matches = EPSG_AUTHORITY.findall(wkt)
    codes = [int(m) for m in matches if int(m) not in _AUXILIARY_EPSG]
    if codes:
        return f"EPSG:{codes[-1]}"
    return None


def compute_extent(ds: xr.Dataset, crs: str | None) -> InventoryExtent | None:
    crs = crs or extract_crs(ds)
    bbox = _extent_from_xy(ds)
    if bbox is None:
        bbox = _extent_from_geotransform(ds)
    if bbox is None or crs is None:
        return None
    return InventoryExtent(bbox=bbox, crs=crs)


def _extent_from_xy(ds: xr.Dataset) -> tuple[float, float, float, float] | None:
    x_name = next((c for c in ("x", "X", "lon", "longitude") if c in ds.coords), None)
    y_name = next((c for c in ("y", "Y", "lat", "latitude") if c in ds.coords), None)
    if not x_name or not y_name:
        return None
    x = ds.coords[x_name]
    y = ds.coords[y_name]
    if x.size == 0 or y.size == 0:
        return None
    xmin, xmax = float(x.min()), float(x.max())
    ymin, ymax = float(y.min()), float(y.max())
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    return (xmin, ymin, xmax, ymax)


def _extent_from_geotransform(
    ds: xr.Dataset,
) -> tuple[float, float, float, float] | None:
    if "spatial_ref" not in ds:
        return None
    gt = ds["spatial_ref"].attrs.get("GeoTransform")
    if not gt or not isinstance(gt, str):
        return None
    parts = gt.split()
    if len(parts) < 6:
        return None
    origin_x, pixel_x, _, origin_y, _, pixel_y = (float(p) for p in parts[:6])
    if "x" not in ds.coords or "y" not in ds.coords:
        return None
    width = int(ds.sizes["x"])
    height = int(ds.sizes["y"])
    xmax = origin_x + pixel_x * width
    ymin = origin_y + pixel_y * height
    xmin = min(origin_x, xmax)
    xmax = max(origin_x, xmax)
    y_lo = min(origin_y, ymin)
    y_hi = max(origin_y, ymin)
    return (xmin, y_lo, xmax, y_hi)


def extract_time(ds: xr.Dataset) -> InventoryTime | None:
    time_name = next(
        (d for d in ("time", "t", "Time") if d in ds.dims or d in ds.coords),
        None,
    )
    if not time_name or time_name not in ds.coords:
        return None
    coord = ds.coords[time_name]
    count = int(ds.sizes.get(time_name, coord.size))
    if count == 0:
        return InventoryTime(dim=time_name, count=0, values=None, start=None, end=None)
    series = pd.to_datetime(coord.values, errors="coerce")
    valid = series[~pd.isna(series)]
    start = end = None
    values: list[str] | None = None
    if len(valid):
        start = pd.Timestamp(valid[0]).isoformat().replace("+00:00", "Z")
        end = pd.Timestamp(valid[-1]).isoformat().replace("+00:00", "Z")
    if count <= TIME_VALUES_MAX:
        values = [_iso_timestamp(v) for v in series]
    return InventoryTime(
        dim=time_name,
        values=values,
        start=start,
        end=end,
        count=count,
    )


def _iso_timestamp(value: object) -> str:
    if pd.isna(value):
        return "NaT"
    return pd.Timestamp(value).isoformat().replace("+00:00", "Z")


def _var_nodata(ds: xr.Dataset, name: str) -> float | int | None:
    da = ds[name]
    for key in ("_FillValue", "missing_value", "nodata"):
        if key in da.attrs:
            val = da.attrs[key]
            if val is None:
                return None
            if isinstance(val, (int, float, np.integer, np.floating)):
                return int(val) if isinstance(val, (int, np.integer)) else float(val)
    fill = da.encoding.get("_FillValue")
    if fill is not None and isinstance(fill, (int, float, np.integer, np.floating)):
        return int(fill) if isinstance(fill, (int, np.integer)) else float(fill)
    return None


def _var_chunks(ds: xr.Dataset, name: str) -> dict[str, int]:
    da = ds[name]
    raw = da.encoding.get("chunks")
    if not raw:
        return {}
    if isinstance(raw, tuple | list):
        return {dim: int(size) for dim, size in zip(da.dims, raw, strict=False)}
    if isinstance(raw, dict):
        return {str(k): int(v) for k, v in raw.items()}
    return {}


def _is_renderable(dims: tuple[str, ...]) -> bool:
    return len(set(dims) & SPATIAL_DIMS) >= 2


def _tile_dataset_url(
    store_id: str,
    uri: str,
    path: str,
    access: StoreAccess,
) -> str:
    """Location passed as TiTiler ``?url=`` (filesystem path or s3 URI)."""
    if access.mode == "filesystem":
        target = access.store_open_target(store_id)
        assert not isinstance(target, str)
        return target.resolve().as_posix()
    return uri


def _tile_templates(
    store_id: str,
    ds: xr.Dataset,
    uri: str,
    path: str,
    time_info: InventoryTime | None,
    access: StoreAccess,
    crs: str | None,
    render_capabilities: dict,
) -> dict[str, str]:
    dataset_url = quote(_tile_dataset_url(store_id, uri, path, access), safe="")
    crs_sel = f"&coord_crs={quote(crs, safe='')}" if crs else ""

    # Advertise the pyramid so the viewer can pick a level per zoom. The template
    # itself stays zoom-agnostic: {z} is filled in by the client, and the API resolves
    # the level from it.
    levels = _store_levels(store_id, access)
    level_q = "&auto_level=true" if levels else ""

    templates: dict[str, str] = {}
    for name in sorted(ds.data_vars):
        da = ds[name]
        if not _is_renderable(da.dims):
            continue
        variable = quote(name, safe="")
        cap = render_capabilities.get(name)
        if cap is None:
            continue
        time_label = time_info.start if time_info else None
        vis_pairs = titiler_query_from_defaults(cap, time_label=time_label)
        vis_q = encode_query_pairs(vis_pairs)
        query = f"url={dataset_url}&variable={variable}&{vis_q}{crs_sel}{level_q}"
        templates[name] = (
            f"{TILE_URL_PREFIX}/tiles/{TILE_MATRIX_SET}/{{z}}/{{x}}/{{y}}.png?{query}"
        )
    return templates


def _store_levels(store_id: str, access: StoreAccess) -> list[dict[str, object]]:
    """Resolution levels available for a store, for inventory consumers.

    Empty for a store without a pyramid, which callers read as "serve L0 only".

    Prefers the GeoZarr ``multiscales.layout``, which carries each level's absolute
    ``spatial:transform`` in the root attributes: one metadata read, no level opened.
    The group-scanning fallback opens every level to read its ``x`` step, which on a
    remote store costs ~4 s per store (measured against OVH: 15.9 s of a ~20 s
    inventory for four stores, versus one attribute read each).
    """
    from geoaicubes.io.levels import base_level, level_for_group
    from geoaicubes.io.store_cache import overview_groups

    try:
        target = access.store_open_target(store_id)
    except Exception:
        return []
    if not is_remote_target(target) and not Path(target).is_dir():
        return []

    from_layout = _levels_from_layout(target)
    if from_layout:
        return [_level_row(lv) for lv in from_layout]

    out: list[dict[str, object]] = []
    try:
        out.append(_level_row(base_level(target)))
        for group in overview_groups(target):
            level = level_for_group(target, group)
            if level is not None:
                out.append(_level_row(level))
    except Exception:
        return []
    return out


def _levels_from_layout(target: str | Path) -> list[Any]:
    """Levels straight from ``multiscales.layout``; ``[]`` when the store has none."""
    from geoaicubes.io.levels import Level

    try:
        from geoaicubes.io.geozarr import load_layout

        layout = load_layout(target)
    except Exception:
        return []
    out: list[Any] = []
    for entry in layout:
        asset = str(entry.get("asset") or "")
        affine = entry.get("spatial:transform")
        if not asset or not isinstance(affine, list) or len(affine) < 6:
            continue
        try:
            resolution = abs(float(affine[0]))
        except (TypeError, ValueError):
            continue
        if resolution <= 0:
            continue
        is_root = entry.get("derived_from") is None
        leaf = asset.rsplit("/", 1)[-1]
        factor = int(leaf[1:]) if leaf.startswith("L") and leaf[1:].isdigit() else 1
        out.append(
            Level(
                name="L0" if is_root else asset,
                group=None if is_root else asset,
                resolution=resolution,
                factor=1 if is_root else factor,
            )
        )
    return out


def _level_row(level: Any) -> dict[str, object]:
    return {
        "name": level.name,
        "group": level.group,
        "resolution": level.resolution,
        "factor": level.factor,
    }


def is_remote_target(target: str | Path) -> bool:
    return isinstance(target, str) and "://" in target


def get_store_inventory(
    store_id: str,
    access: StoreAccess | None = None,
    *,
    probe_reads: bool = True,
) -> ZarrStoreInventory | None:
    """Return one store if it exists in the current discovery set."""
    cfg = access or get_store_access_from_env()
    if store_id not in discover_store_ids(cfg):
        return None
    return introspect_store(store_id, cfg, probe_reads=probe_reads)
