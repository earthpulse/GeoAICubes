"""Choose which resolution level a tile request should read.

Overviews in a Zarr store are inert until the tiler asks for them:
``rio_tiler.io.xarray.XarrayReader`` has no multiscale support and always reads the
array it is handed. Measured on ``orto``, one z13 tile:

    level        latency    round-trips      bytes
    L0 0.25 m     3268 ms           1800    795.7 MB
    L8 2 m         362 ms            144     11.9 MB
    L64 16 m        60 ms              8      0.66 MB

So the win is real but only exists once something maps zoom -> level. That is what this
module does, for both the HTTP tiler and any direct caller.

The rule is resolution-driven, not "always pick the coarsest": a level is usable when
its ground resolution is at least as fine as the tile's, so the renderer downsamples a
little rather than upsampling a lot.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

WEB_MERCATOR_HALF_WORLD = 20037508.342789244

#: Result cache for :func:`level_from_query`, keyed on ``(store, zoom, tile_size,
#: enabled, prefer)``.
#:
#: Selection is deterministic for those inputs: it reads ``multiscales.layout`` (or the
#: group listing) and never the data. Recomputing it per request measured 4.1 ms on a
#: warm local store, which is pure overhead on a z13 tile that renders in ~60 ms, and
#: it happens before the tile cache can help because the *group* is part of the query.
#:
#: Bounded because a serving process sees one entry per (store, zoom) pair: with
#: z10-z18 and a handful of stores that is a few dozen keys.
#:
#: ``geoaicubes optimise`` rewrites a store in place, so a cached result can outlive the
#: pyramids it describes. :func:`clear_level_cache` exists for that path; the API also
#: restarts on redeploy, which clears it, and a stale entry at worst serves a level that
#: exists but is one step off - which the tile cache's own store version then
#: invalidates the rendered bytes for.
_LEVEL_CACHE_MAX = 256


def tile_resolution_m(zoom: int, tile_size: int = 256) -> float:
    """Ground resolution of one pixel in a Web Mercator tile, in metres.

    Exact at the equator and increasingly fine towards the poles, which only makes the
    choice conservative in the safe direction (a finer level than strictly needed).
    """
    return (2 * WEB_MERCATOR_HALF_WORLD) / (tile_size * 2**zoom)


@dataclass(frozen=True)
class Level:
    """One available resolution level of a store."""

    name: str
    group: str | None  # None for the base array at the root
    resolution: float  # metres per pixel
    factor: int = 1

    @property
    def is_base(self) -> bool:
        return self.group is None


def select_level(
    levels: list[Level],
    *,
    zoom: int,
    tile_size: int = 256,
    prefer: str = "finer",
) -> Level:
    """Pick the level to serve for *zoom*.

    ``prefer="finer"`` picks the coarsest level that is still at least as fine as the
    tile (the safe default: no visible softening). ``prefer="cheapest"`` picks the
    coarsest level regardless, which is faster and visibly softer.

    Falls back to the base level if no level qualifies, so a store without overviews
    behaves exactly as before.
    """
    if not levels:
        msg = "no levels to choose from"
        raise ValueError(msg)

    base = next((lv for lv in levels if lv.is_base), min(levels, key=_factor))
    target = tile_resolution_m(zoom, tile_size)

    ordered = sorted(levels, key=lambda lv: lv.resolution)  # finest first
    if prefer == "cheapest":
        # Coarsest that is not so coarse it upsamples beyond the tile target.
        eligible = [lv for lv in ordered if lv.resolution <= target] or [base]
        return eligible[-1]

    # "finer": coarsest level whose pixels are still finer than the output.
    finer = [lv for lv in ordered if lv.resolution <= target]
    return finer[-1] if finer else base


def _factor(level: Level) -> int:
    return level.factor


def level_from_query(
    store: str | Path,
    *,
    zoom: int,
    tile_size: int = 256,
    enabled: bool = True,
    prefer: str = "finer",
) -> Level | None:
    """Resolve the level for a store and zoom, or ``None`` when disabled.

    Returns ``None`` rather than raising when the store has no pyramid: the caller then
    leaves ``group`` unset and the base array is served, exactly as before this existed.

    Prefers the GeoZarr ``multiscales.layout`` when present - one metadata read that
    carries each level's resolution - and falls back to scanning groups. The fallback
    matters because a store built before GeoZarr metadata existed still has to serve.

    Memoised: see :data:`_LEVEL_CACHE_MAX`. Call :func:`clear_level_cache` after
    rewriting a store's pyramids in the same process.
    """
    if not enabled:
        return None
    return _level_from_query_cached(
        str(store), int(zoom), int(tile_size), prefer
    )


@lru_cache(maxsize=_LEVEL_CACHE_MAX)
def _level_from_query_cached(
    store: str, zoom: int, tile_size: int, prefer: str
) -> Level | None:
    """Uncached body of :func:`level_from_query`.

    ``enabled`` is handled by the caller, which keeps this cacheable on inputs only.
    """
    layout_levels = _levels_from_layout(store)
    if layout_levels is not None:
        return _choose(layout_levels, zoom=zoom, tile_size=tile_size, prefer=prefer)

    from geoaicubes.io.store_cache import overview_groups

    groups = overview_groups(store)
    if not groups:
        return None
    levels = [level_for_group(store, g) for g in groups]
    levels = [lv for lv in levels if lv is not None]
    if not levels:
        return None
    return _choose(
        [base_level(store), *levels], zoom=zoom, tile_size=tile_size, prefer=prefer
    )


def store_levels(store: str | Path) -> list[Level]:
    """Every level a store exposes, base first, memoised.

    Same sources as :func:`level_from_query` (GeoZarr ``multiscales.layout`` first,
    group scan as fallback) but returns the whole list. Callers that must pick *one*
    level across two stores - change detection diffing a pair - need the full ladder
    to find a factor both sides share; asking each store for its own best level
    independently is what produces mismatched resolutions.

    ``[]`` for a store with no pyramid, which callers read as "L0 only".
    """
    return list(_store_levels_cached(str(store)))


@lru_cache(maxsize=_LEVEL_CACHE_MAX)
def _store_levels_cached(store: str) -> tuple[Level, ...]:
    """Uncached body of :func:`store_levels`.

    Memoised for the same reason as level selection: a serving process sees one entry
    per store, and this runs before the tile cache can help.
    """
    layout_levels = _levels_from_layout(store)
    if layout_levels is not None:
        return tuple(layout_levels)

    from geoaicubes.io.store_cache import overview_groups

    try:
        groups = overview_groups(store)
    except Exception:
        logger.debug("could not list overview groups for %s", store, exc_info=True)
        return ()
    if not groups:
        return ()

    out: list[Level] = []
    try:
        out.append(base_level(store))
    except Exception:
        logger.debug("could not read base resolution for %s", store, exc_info=True)
    for group in groups:
        try:
            level = level_for_group(store, group)
        except Exception:
            level = None
        if level is not None:
            out.append(level)
    return tuple(out)


def clear_level_cache() -> None:
    """Drop memoised selections (after rewriting a store's ``overviews/`` group)."""
    _level_from_query_cached.cache_clear()
    _store_levels_cached.cache_clear()


def level_cache_info() -> Any:
    """Cache counters for :func:`level_from_query` (diagnostics and tests).

    Exposed rather than letting callers reach through to the private decorated
    function, so memoisation can be asserted without importing internals.
    """
    return _level_from_query_cached.cache_info()


def _choose(
    levels: list[Level], *, zoom: int, tile_size: int, prefer: str
) -> Level | None:
    chosen = select_level(levels, zoom=zoom, tile_size=tile_size, prefer=prefer)
    return None if chosen.is_base else chosen


def _levels_from_layout(store: str | Path) -> list[Level] | None:
    """Levels from GeoZarr ``multiscales.layout``, or ``None`` if absent.

    Reads only the root group's attributes. The absolute ``spatial:transform`` on each
    entry gives the resolution directly, so no level has to be opened.
    """
    try:
        from geoaicubes.io.geozarr import load_layout

        layout = load_layout(store)
    except Exception:
        return None
    if not layout:
        return None

    out: list[Level] = []
    for entry in layout:
        asset = str(entry.get("asset") or "")
        affine = entry.get("spatial:transform")
        if not asset or not isinstance(affine, list) or len(affine) < 6:
            continue
        try:
            # GDAL order: [dx, 0, x0, 0, dy, y0]; resolution is index 0.
            res = abs(float(affine[0]))
        except (TypeError, ValueError):
            continue
        if res <= 0:
            continue
        # The root of the pyramid is the entry nothing else derives from.
        is_root = entry.get("derived_from") is None
        out.append(
            Level(
                name="L0" if is_root else asset,
                group=None if is_root else asset,
                resolution=res,
                factor=1 if is_root else _factor_from_asset(asset),
            )
        )
    return out or None


def _factor_from_asset(asset: str) -> int:
    leaf = asset.rsplit("/", 1)[-1]
    if leaf.startswith("L") and leaf[1:].isdigit():
        return int(leaf[1:])
    return 1


def base_level(store: str | Path) -> Level:
    """The root array's own resolution, read from its coordinates."""
    res = _resolution_of_group(store, None)
    return Level(name="L0", group=None, resolution=res, factor=1)


def level_for_group(store: str | Path, group: str) -> Level | None:
    """Build a :class:`Level` for one ``overviews/L<n>`` group."""
    factor = _factor_from_group(group)
    res = _resolution_of_group(store, group)
    if res <= 0:
        return None
    return Level(name=f"L{factor}", group=group, resolution=res, factor=factor)


def _factor_from_group(group: str) -> int:
    leaf = group.rsplit("/", 1)[-1]
    if leaf.startswith("L") and leaf[1:].isdigit():
        return int(leaf[1:])
    return 0


def _resolution_of_group(store: str | Path, group: str | None) -> float:
    """Metres per pixel, from the x coordinate step. 0.0 when unreadable.

    Read with ``consolidated=False``: this is called right after a level is written,
    when the root metadata has not been refreshed yet.
    """
    import numpy as np
    import xarray as xr

    from geoaicubes.io.store_cache import build_store

    try:
        ds = xr.open_zarr(
            build_store(store), group=group, consolidated=False, chunks=None
        )
        try:
            if "x" not in ds.coords or ds.sizes.get("x", 0) < 2:
                return 0.0
            step = float(np.abs(ds["x"].values[1] - ds["x"].values[0]))
        finally:
            ds.close()
    except Exception:
        logger.debug("could not read resolution for %s group=%s", store, group)
        return 0.0
    return step if math.isfinite(step) and step > 0 else 0.0
