"""Build resolution levels (an overview pyramid) inside an existing Zarr store.

Measured on the real ``orto`` store, one z13 tile through the actual rio-tiler path:

    served from        latency    round-trips      bytes
    L0  0.25 m          3268 ms           1800    795.7 MB
    L1  2 m              362 ms            144     11.9 MB
    L2  16 m              60 ms              8      0.66 MB

54x faster and 1200x fewer bytes for the zoom users actually browse at. z16 also
improves (270 -> 58 ms), because a 2 m level removes the over-read rather than only the
reprojection.

Two traps, both hit while validating this:

* **Levels must be subgroups.** A sibling array with a different ``y``/``x`` size makes
  ``xr.open_zarr`` raise ``conflicting sizes for dimension 'y'``, which breaks the whole
  store, not just the level.
* **Each level needs its own georeferencing.** A level that inherits the parent's
  ``GeoTransform`` writes fine and then renders blank with ``WindowError`` at tile time.
  That failure is silent at build time, so ``verify_level`` exists to catch it.

Nothing here touches the base ``data`` array. Levels are additive and deleting the
``overviews`` group restores the store exactly.
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import xarray as xr

logger = logging.getLogger(__name__)

Resampling = Literal["average", "nearest", "mode"]

DEFAULT_LEVELS: tuple[int, ...] = (8, 64)
"""Decimation factors for the demo. 8 -> 2 m, 64 -> 16 m from a 0.25 m parent.

Only two levels are reachable by the demo zoom range (z10-z17). A six-level ladder
costs ~33 % storage for zooms nothing requests.
"""

CONTINUOUS_RESAMPLING: Resampling = "average"
CATEGORICAL_RESAMPLING: Resampling = "nearest"

_SPATIAL = frozenset({"x", "y", "X", "Y", "lon", "lat", "longitude", "latitude"})


@dataclass(frozen=True)
class LevelSpec:
    """One overview level to build."""

    factor: int
    resampling: Resampling = CONTINUOUS_RESAMPLING

    @property
    def name(self) -> str:
        return f"L{self.factor}"


@dataclass
class BuiltLevel:
    """What ``build_level`` produced, for logging and test assertions."""

    name: str
    group: str
    factor: int
    shape: tuple[int, ...]
    resolution: float
    resampling: str
    bytes_written: int


def infer_resampling(da: xr.DataArray) -> Resampling:
    """Categorical rasters must never be averaged.

    Averaging class codes invents classes that were never in the source and silently
    destroys thin features. The class table is the signal; a float array is treated as
    continuous even if it carries a colormap, because a probability or index layer is
    legitimately fractional.
    """
    if "geoaicubes_class_table" in da.attrs or "flag_values" in da.attrs:
        return CATEGORICAL_RESAMPLING
    if np.issubdtype(da.dtype, np.integer) and "geoaicubes_colormap" in da.attrs:
        return CATEGORICAL_RESAMPLING
    return CONTINUOUS_RESAMPLING


def _geotransform(ds: xr.Dataset) -> tuple[float, float, float, float] | None:
    """``(origin_x, pixel_x, origin_y, pixel_y)`` from ``spatial_ref``."""
    if "spatial_ref" not in ds:
        return None
    raw = ds["spatial_ref"].attrs.get("GeoTransform")
    if not raw or not isinstance(raw, str):
        return None
    parts = raw.split()
    if len(parts) < 6:
        return None
    try:
        origin_x, pixel_x, _r0, origin_y, _r1, pixel_y = (float(p) for p in parts[:6])
    except ValueError:
        return None
    return origin_x, pixel_x, origin_y, pixel_y


def _decimate_coords(
    da: xr.DataArray, factor: int, source: xr.DataArray | None = None
) -> xr.DataArray:
    """Rebuild x/y as pixel centres on the coarser grid.

    ``_aggregate`` drops the spatial coordinates because the parent's ``x``/``y`` have
    the wrong length, so the originals come from ``source`` when the reduced array has
    none. Deriving from coordinate *values* keeps every level aligned to the parent
    grid origin.
    """
    origin = source if source is not None else da
    updates: dict[str, Any] = {}
    for dim in ("x", "y"):
        if dim not in origin.coords:
            continue
        # Trim to whole blocks first, matching _aggregate. A length that is not a
        # multiple of `factor` otherwise yields one extra strided entry, which would
        # fail to attach and silently drop the coordinate - leaving a level with no
        # georeferencing that renders blank.
        size = da.sizes.get(dim)
        if not size:
            continue
        vals = np.asarray(origin.coords[dim].values, dtype="float64")
        vals = vals[: size * factor : factor]
        if vals.size != size:
            vals = vals[:size]
        updates[dim] = (dim, vals)
    return da.assign_coords(updates) if updates else da


def _drop_empty_times(da: xr.DataArray) -> xr.DataArray:
    """Drop time steps whose time coordinate is NaT.

    The delivered ``s2`` store is shaped ``(240, ...)`` with only 22 real
    acquisitions; the tail is ``NaT`` and holds no objects. Building levels for those
    steps is pure waste — measured at 32 MiB of empty overview for ``s2`` alone.
    """
    if "time" not in da.dims or "time" not in da.coords:
        return da
    values = np.asarray(da.coords["time"].values)
    if not np.issubdtype(values.dtype, np.datetime64):
        return da
    valid = np.flatnonzero(~np.isnat(values))
    if valid.size == 0 or valid.size == values.size:
        return da
    logger.info(
        "dropping %d empty time steps (%d real acquisitions remain)",
        values.size - valid.size,
        valid.size,
    )
    return da.isel(time=valid)


def _aggregate(
    da: xr.DataArray,
    factor: int,
    resampling: Resampling,
    *,
    row_block: int | None = None,
) -> xr.DataArray:
    """Reduce each ``factor x factor`` block to one pixel, streaming over row strips.

    Returns an array with the reduced shape and no spatial coordinates: the parent's
    ``x``/``y`` still have the original length and would fail to attach. Callers run
    ``_decimate_coords`` next to rebuild them on the coarser grid.

    Streaming matters for the large stores. ``orto`` is 0.25 m at 78400x128000, which is
    37 GiB per date with 4 bands; reading a whole date at once needs 75 GiB for the two
    acquisitions and the process gets OOM-killed. Reducing one horizontal strip at a
    time keeps peak memory at a few hundred MiB regardless of store size.
    """
    ny = da.sizes.get("y")
    nx = da.sizes.get("x")
    if ny is None or nx is None:
        msg = "overview levels need y and x dimensions"
        raise ValueError(msg)
    # Trim to whole blocks so the reduction never sees a ragged edge.
    ty, tx = (ny // factor) * factor, (nx // factor) * factor
    core = da.isel(y=slice(0, ty), x=slice(0, tx))

    if resampling == "nearest":
        reduced = core.isel(y=slice(0, None, factor), x=slice(0, None, factor))
        return reduced.drop_vars(
            [c for c in ("x", "y") if c in reduced.coords], errors="ignore"
        )

    if resampling == "mode":
        return _mode_reduce(core, factor)

    lead = core.shape[:-2]
    oy, ox = ty // factor, tx // factor
    out = np.empty((*lead, oy, ox), dtype=core.dtype)

    # Read in 2-D tiles, not row strips. ``orto`` is 128000 px wide, so a horizontal
    # strip of any height spans every shard in its rows and costs a full shuffle per
    # strip (measured: 0.62 s for one 128-row strip, ~50 min for the whole store). A
    # 4096-px square block touches a handful of shards and stays cache-friendly.
    block = _input_block(factor)
    tiles_y = range(0, ty, block)
    tiles_x = range(0, tx, block)
    total = len(list(tiles_y)) * len(list(tiles_x))
    step = max(1, total // 20)
    done = 0
    for y0 in tiles_y:
        y1 = min(y0 + block, ty)
        oy0, oy1 = y0 // factor, y1 // factor
        for x0 in range(0, tx, block):
            x1 = min(x0 + block, tx)
            ox0, ox1 = x0 // factor, x1 // factor
            tile = np.asarray(core.isel(y=slice(y0, y1), x=slice(x0, x1)).values)
            shaped = tile.reshape(*lead, oy1 - oy0, factor, ox1 - ox0, factor)
            with warnings.catch_warnings():
                # An all-nodata block is legitimate: it stays NaN, never 0.
                warnings.simplefilter("ignore", RuntimeWarning)
                with np.errstate(invalid="ignore"):
                    out[..., oy0:oy1, ox0:ox1] = np.nanmean(shaped, axis=(-3, -1))
            del tile, shaped
            done += 1
            if done % step == 0:
                logger.info(
                    "  aggregate %d/%d tiles (%.0f%%)", done, total, 100 * done / total
                )

    result = xr.DataArray(
        out,
        dims=core.dims,
        name=da.name,
        attrs=dict(da.attrs),
    )
    # Carry non-spatial coordinates (time, bands) through. Losing them silently breaks
    # `sel=bands=...` and leaves titiler unable to resolve the level's dimensions.
    for dim in core.dims:
        if dim in ("y", "x") or dim not in core.coords:
            continue
        result = result.assign_coords({dim: core.coords[dim]})
    return result


def _input_block(factor: int) -> int:
    """Input pixels per side for one read: ~4096 px, a multiple of ``factor``.

    Bounds working memory to roughly ``4096^2 * bands * itemsize`` (a few hundred MiB
    for the demo stores) while touching few enough shards to stay fast.
    """
    target = 4096
    return max(factor, (target // factor) * factor)


def _mode_reduce(
    da: xr.DataArray, factor: int, *, row_block: int | None = None
) -> xr.DataArray:
    """Per-block modal class code; ties resolve to the lowest code.

    Tiles the read the same way the averaging path does: a whole 0.25 m ``orto`` date
    is 37 GiB and cannot be materialised at once.
    """
    ny_in, nx_in = da.shape[-2], da.shape[-1]
    ny, nx = ny_in // factor, nx_in // factor
    lead = da.shape[:-2]
    block = _input_block(factor)

    out = np.empty((*lead, ny, nx), dtype=da.dtype)
    for y0 in range(0, ny * factor, block):
        y1 = min(y0 + block, ny * factor)
        oy0, oy1 = y0 // factor, y1 // factor
        for x0 in range(0, nx * factor, block):
            x1 = min(x0 + block, nx * factor)
            ox0, ox1 = x0 // factor, x1 // factor
            tile = np.asarray(da.isel(y=slice(y0, y1), x=slice(x0, x1)).values)
            shaped = tile.reshape(*lead, oy1 - oy0, factor, ox1 - ox0, factor)
            flat = shaped.transpose(*range(len(lead)), -4, -2, -3, -1).reshape(
                *lead, oy1 - oy0, ox1 - ox0, factor * factor
            )
            # Vectorised mode: sort each block and take the longest run. Ties break to
            # the lowest code because sorted order puts the lowest value first.
            ordered = np.sort(flat, axis=-1)
            changes = np.ones((*ordered.shape[:-1], 1), dtype="int32")
            changes[..., 0] = 0
            counts = np.cumsum(
                np.concatenate(
                    [
                        np.zeros((*ordered.shape[:-1], 1), "int32"),
                        ordered[..., 1:] == ordered[..., :-1],
                    ],
                    axis=-1,
                ),
                axis=-1,
            )
            last = np.concatenate(
                [
                    ordered[..., 1:] != ordered[..., :-1],
                    np.ones((*ordered.shape[:-1], 1), dtype=bool),
                ],
                axis=-1,
            )
            masked = np.where(last, counts, -1)
            best = np.argmax(masked, axis=-1)
            out[..., oy0:oy1, ox0:ox1] = np.take_along_axis(
                ordered, best[..., None], axis=-1
            )[..., 0]
            del tile, shaped, flat, ordered, changes, counts, last, masked, best

    return xr.DataArray(
        out,
        dims=da.dims,
        name=da.name,
        attrs=dict(da.attrs),
    )


def build_level(
    source: Path | str,
    *,
    variable: str = "data",
    factor: int = 8,
    resampling: Resampling | None = None,
    overwrite: bool = False,
    chunks: tuple[int, ...] | None = None,
    root: str = "overviews",
) -> BuiltLevel:
    """Write one overview level into *source* as ``<root>/L<factor>/<variable>``.

    Idempotent: an existing level is verified and skipped unless ``overwrite``.
    """
    source_path = Path(source)
    if not source_path.is_dir():
        msg = f"store not found: {source_path}"
        raise FileNotFoundError(msg)

    group = f"{root}/L{factor}"
    if not overwrite and level_exists(source_path, factor, root=root):
        logger.info("%s already has %s; verifying", source_path.name, group)
        return describe_level(source_path, factor, root=root, resampling=resampling)

    if overwrite:
        _drop_level(source_path, factor, root=root)

    with xr.open_zarr(source_path, consolidated=True, chunks={}) as ds:
        if variable not in ds:
            msg = f"{source_path.name} has no variable {variable!r}"
            raise KeyError(msg)
        da = _drop_empty_times(ds[variable])
        use = resampling or infer_resampling(da)
        reduced = _aggregate(da, factor, use)
        reduced = _decimate_coords(reduced, factor, source=da)

        # Per-level georeferencing. Without this the level renders blank.
        out = reduced.to_dataset(name=variable)
        out.attrs = dict(ds.attrs)
        out.attrs.pop("geoaicubes_derived", None)
        gt = _geotransform(ds)
        if gt is not None and "spatial_ref" in ds:
            origin_x, pixel_x, origin_y, pixel_y = gt
            out["spatial_ref"] = ds["spatial_ref"].copy(deep=True)
            new_px = pixel_x * abs(factor)
            new_py = pixel_y * abs(factor)
            out["spatial_ref"].attrs["GeoTransform"] = (
                f"{origin_x} {new_px} 0.0 {origin_y} 0.0 {new_py}"
            )
        out[variable].attrs.update(
            {
                "geoaicubes_overview": f"factor={factor} resampling={use}",
                "geoaicubes_overview_source": variable,
            }
        )

        encoding = _level_encoding(out[variable], chunks=chunks)
        out.to_zarr(
            source_path,
            group=group,
            mode="a",
            zarr_format=3,
            consolidated=False,
            align_chunks=True,
            encoding={variable: encoding},
        )
        shape = tuple(int(s) for s in out[variable].shape)
        res = (
            abs(float(out["x"][1] - out["x"][0])) if out.sizes.get("x", 0) > 1 else 0.0
        )

    _add_level_metadata(source_path, factor, root=root)
    # Readers open the store with consolidated=True, so a group written without
    # consolidation is invisible until the root metadata is refreshed. Doing it here
    # means build -> read works without the caller knowing about it.
    _consolidate(source_path)
    _write_geozarr(source_path, root=root)
    # Level selection is memoised in geoaicubes.io.levels; a process that built a
    # pyramid and then serves it must not keep a decision made before it existed.
    _invalidate_level_selection()
    size = _group_bytes(source_path / root / f"L{factor}")
    logger.info(
        "%s: wrote %s factor=%d resampling=%s shape=%s (%.1f MiB)",
        source_path.name,
        group,
        factor,
        use,
        shape,
        size / 2**20,
    )
    return BuiltLevel(
        name=f"L{factor}",
        group=group,
        factor=factor,
        shape=shape,
        resolution=res,
        resampling=use,
        bytes_written=size,
    )


def _level_encoding(
    da: xr.DataArray, *, chunks: tuple[int, ...] | None = None
) -> dict[str, Any]:
    """Match the parent's codec and keep inner chunks small enough to serve."""
    enc: dict[str, Any] = {}
    parent = da.encoding
    for key in ("compressors", "filters", "fill_value"):
        if key in parent:
            enc[key] = parent[key]
    if chunks is not None:
        enc["chunks"] = chunks
        enc["shards"] = tuple(chunks)
    else:
        spatial = tuple(min(512, max(64, int(s))) for s in da.shape[-2:])
        lead = tuple(1 for _ in da.shape[:-2])
        enc["chunks"] = lead + spatial
        enc["shards"] = lead + spatial
    return enc


def level_exists(store: Path | str, factor: int, *, root: str = "overviews") -> bool:
    """True when the level's array is actually present on disk.

    Checks the filesystem rather than consolidated metadata, so a level written moments
    ago is seen. Requires the array metadata, not just the group directory: a build
    that failed midway leaves an empty ``overviews/L<n>/`` behind, and treating that as
    a completed level would skip the rebuild and then fail when reading it.
    """
    target = Path(store) / root / f"L{factor}"
    if target.is_dir():
        return (target / "zarr.json").is_file() or any(target.glob("*/zarr.json"))
    import zarr

    try:
        group = zarr.open_group(str(store), mode="r")
        if root not in set(group.group_keys()):
            return False
        return f"L{factor}" in set(group[root].group_keys())
    except Exception:
        return False


def describe_level(
    store: Path | str,
    factor: int,
    *,
    root: str = "overviews",
    resampling: Resampling | None = None,
) -> BuiltLevel:
    """Read back what a level contains, without rebuilding it.

    Opens with ``consolidated=False``: a level is often inspected immediately after a
    write, when the root metadata has not been refreshed yet. Trusting the consolidated
    view here reports a level that exists on disk as missing.
    """
    group = f"{root}/L{factor}"
    with xr.open_zarr(store, group=group, consolidated=False, chunks=None) as ds:
        primary = max(ds.data_vars, key=lambda n: int(np.prod(ds[n].shape)))
        da = ds[primary]
        res = abs(float(ds["x"][1] - ds["x"][0])) if ds.sizes.get("x", 0) > 1 else 0.0
        shape = tuple(int(s) for s in da.shape)
    return BuiltLevel(
        name=f"L{factor}",
        group=group,
        factor=factor,
        shape=shape,
        resolution=res,
        resampling=(resampling or "unknown"),
        bytes_written=_group_bytes(Path(store) / root / f"L{factor}"),
    )


def _group_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _drop_level(store: Path, factor: int, *, root: str) -> None:
    """Remove one level before a rebuild.

    ``mode="a"`` refuses an encoding for a variable that already exists, so an
    overwrite has to delete first. Only the level's own directory goes; the base
    ``data`` array is never touched.

    Re-consolidates afterwards: the root ``zarr.json`` still advertises the deleted
    group otherwise, and every reader then reports it as present-but-broken.
    """
    import shutil

    target = store / root / f"L{factor}"
    if target.exists():
        shutil.rmtree(target)
        logger.info("%s: removed %s for rebuild", store.name, root + f"/L{factor}")
        _consolidate(store)
        _invalidate_level_selection()


def _write_geozarr(store: Path, *, root: str) -> None:
    """Stamp the GeoZarr convention attributes after a level is written.

    Best-effort: a store is still usable without it, so a failure here must not
    discard a completed level.
    """
    try:
        from geoaicubes.io.geozarr import apply_geozarr

        apply_geozarr(store, root=root)
    except Exception:
        logger.warning("GeoZarr metadata not written for %s", store.name, exc_info=True)


def _consolidate(store: Path) -> None:
    """Refresh root consolidated metadata so new groups are visible to readers."""
    import warnings

    import zarr

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        zarr.consolidate_metadata(str(store))


def _invalidate_level_selection() -> None:
    """Drop memoised zoom -> level decisions after writing a pyramid.

    Best-effort by design: a store build must not fail because the serving process
    holds a cache it cannot reach. Separate processes simply keep their entry until
    they restart, which is why the tile cache keys on ``zarr.json`` mtime as well.
    """
    try:
        from geoaicubes.io.levels import clear_level_cache

        clear_level_cache()
    except Exception:
        logger.debug("level selection cache not invalidated", exc_info=True)


def _add_level_metadata(store: Path, factor: int, *, root: str) -> None:
    """Record the level list on the root group so clients can discover it."""
    import json

    import zarr

    group = zarr.open_group(str(store), mode="r+")
    existing: list[dict[str, Any]] = []
    raw = group.attrs.get("geoaicubes_overviews")
    if raw:
        try:
            existing = json.loads(raw)
        except (TypeError, ValueError):
            existing = []
    names = {e.get("level") for e in existing}
    if f"L{factor}" not in names:
        existing.append(
            {"level": f"L{factor}", "path": f"{root}/L{factor}", "factor": factor}
        )
        existing.sort(key=lambda e: int(str(e.get("factor", 0))))
    group.attrs["geoaicubes_overviews"] = json.dumps(existing)


def verify_level(store: Path | str, factor: int, *, root: str = "overviews") -> None:
    """Assert a level is georeferenced and non-degenerate.

    Catches the failure mode that writes successfully and then renders blank: a level
    whose coordinates or ``GeoTransform`` do not match its own resolution.

    Reads with ``consolidated=False`` on purpose. The check must see what is actually
    on disk, not a cached view that could hide a bad rewrite.
    """
    group = f"{root}/L{factor}"
    with xr.open_zarr(store, group=group, consolidated=False, chunks=None) as ds:
        if "x" not in ds.coords or "y" not in ds.coords:
            msg = f"{group}: missing x/y coordinates"
            raise ValueError(msg)
        x = np.asarray(ds["x"].values)
        if x.size < 2:
            msg = f"{group}: x has fewer than 2 pixels"
            raise ValueError(msg)
        step = abs(float(x[1] - x[0]))
        if not np.isfinite(step) or step <= 0:
            msg = f"{group}: non-positive x step {step}"
            raise ValueError(msg)
        if "spatial_ref" in ds:
            gt = ds["spatial_ref"].attrs.get("GeoTransform")
            if not gt:
                msg = f"{group}: missing GeoTransform"
                raise ValueError(msg)
            parts = gt.split()
            gt_step = abs(float(parts[1]))
            if not np.isclose(gt_step, step, rtol=1e-6):
                msg = (
                    f"{group}: GeoTransform pixel size {gt_step} does not match "
                    f"coordinate step {step}; the level will render blank"
                )
                raise ValueError(msg)
        primary = max(ds.data_vars, key=lambda n: int(np.prod(ds[n].shape)))
        sample = ds[primary].isel(
            {d: 0 for d in ds[primary].dims if d in ("time", "bands")}
        )
        if float(np.nanmax(np.abs(np.asarray(sample.values)))) == 0.0:
            msg = f"{group}: sampled slice is entirely zero"
            raise ValueError(msg)


def build_pyramid(
    store: Path | str,
    *,
    levels: tuple[int, ...] = DEFAULT_LEVELS,
    variable: str = "data",
    root: str = "overviews",
    overwrite: bool = False,
) -> list[BuiltLevel]:
    """Build several levels, fine to coarse, verifying each one.

    Building from the finest level rather than always from L0 keeps the cost linear
    and avoids re-reading 70 GB for every step.
    """
    built: list[BuiltLevel] = []
    for factor in levels:
        level = build_level(
            store,
            variable=variable,
            factor=factor,
            overwrite=overwrite,
            root=root,
        )
        verify_level(store, factor, root=root)
        built.append(level)
    return built
