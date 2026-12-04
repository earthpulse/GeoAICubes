"""On-the-fly change tiles: diff two rasters into one 0/1 map tile.

Not a ``TilerFactory``. TiTiler's reader is one ``src_path`` + one ``variable`` by
construction, so a two-source diff cannot be expressed there; this module is a small
hand-written route that reuses the *readers* instead.

What it reuses, and why
-----------------------
* :class:`~geoaicubes.api.tiles.LevelAwareReader` - same open/select/tile path as a
  normal layer, so a change tile is pixel-aligned with the imagery under it.
* :func:`~geoaicubes.api.tiles.resolve_tile_target` - a bare store id works, so the
  URL stays host-agnostic exactly like the inventory templates.
* :func:`~geoaicubes.io.levels.select_level` - **one shared pyramid factor for both
  sides**. This is the single most important thing in the module: read the two
  stores at different ground resolutions and every class boundary lands one pixel
  apart, which reads as "changed" along every edge in the AOI. See
  :func:`shared_change_groups`.
* :func:`~geoaicubes.processing.change.change_mask` - the diff itself, shared with the
  materialised D2.2 change map so the two cannot disagree.

Contract
--------
``GET /tiles/change/{tileMatrixSetId}/{z}/{x}/{y}.png``

Both sides are described with an ``a_``/``b_`` prefix so the query stays readable::

    ?a_url=GeoDataCube_cobertes-...zarr&a_variable=data&a_sel=time=2023-01-01
    &b_url=GeoDataCube_cobertes-...zarr&b_variable=data&b_sel=time=2024-01-01
    &mode=changed&tol=0&ignore=0&tilesize=512

Encoding: ``1`` where the two sides differ, ``0`` where they agree, transparent
everywhere the pixel could not be compared. ``png`` only - rio-tiler's WebP is lossy
at q75, which would blend a 0/1 boundary into colours that are not on the legend.
"""

from __future__ import annotations

import logging
from typing import Annotated

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request, Response
from rio_tiler.errors import TileOutsideBounds
from rio_tiler.models import ImageData

from geoaicubes.api.tile_cache import cache_control_from_env
from geoaicubes.api.tiles import (
    DEFAULT_TILE_SIZE,
    MAX_TILE_SIZE,
    LevelAwareReader,
    resolve_tile_target,
)
from geoaicubes.io.levels import Level, store_levels, tile_resolution_m
from geoaicubes.processing.change import MODE_CHANGED, MODES, change_mask

logger = logging.getLogger(__name__)

CHANGE_MOUNT_PREFIX = "/tiles/change"

#: Colormap per mode. Index 0 is transparent on purpose: with ``mode=changed`` the
#: unchanged area must let the basemap (or the other compare pane) show through,
#: otherwise the tile is an opaque rectangle that hides what is underneath.
#: The alpha on 0 is also what makes an out-of-bounds tile indistinguishable from
#: an in-bounds one with no change - both are empty, which is the honest answer.
COLORMAPS: dict[str, dict[int, tuple[int, int, int, int]]] = {
    MODE_CHANGED: {0: (0, 0, 0, 0), 1: (220, 38, 38, 255)},
    "same": {0: (0, 0, 0, 0), 1: (22, 163, 74, 255)},
}

router = APIRouter(tags=["tiles"], prefix=CHANGE_MOUNT_PREFIX)


@router.get("/{tile_matrix_set_id}/{z}/{x}/{y}.{format}")
def change_tile(
    request: Request,
    tile_matrix_set_id: str,
    z: int,
    x: int,
    y: int,
    format: str,
    a_url: Annotated[str, Query(description="Store id, path or s3:// URI (before)")],
    a_variable: Annotated[str, Query(description="Variable name (before)")],
    b_url: Annotated[str, Query(description="Store id, path or s3:// URI (after)")],
    b_variable: Annotated[str, Query(description="Variable name (after)")],
    a_sel: Annotated[
        list[str] | None, Query(description="dim=value (repeatable)")
    ] = None,
    b_sel: Annotated[
        list[str] | None, Query(description="dim=value (repeatable)")
    ] = None,
    a_group: Annotated[str | None, Query(description="Explicit zarr group")] = None,
    b_group: Annotated[str | None, Query(description="Explicit zarr group")] = None,
    mode: Annotated[str, Query(description=f"One of {MODES}")] = MODE_CHANGED,
    tol: Annotated[float, Query(description="Absolute tolerance; 0 = exact")] = 0.0,
    ignore: Annotated[
        list[float] | None,
        Query(
            description=(
                "Values meaning 'no data' (repeatable). Omit to read them from the "
                "store's class table; pass explicitly to override."
            ),
        ),
    ] = None,
    tilesize: Annotated[int, Query(description="Output tile edge in pixels")] = (
        DEFAULT_TILE_SIZE
    ),
) -> Response:
    """Render the change between two reads of (possibly) two stores as one PNG tile."""
    if tile_matrix_set_id.lower() != "webmercatorquad":
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported tile matrix set: {tile_matrix_set_id}",
        )
    if mode not in MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {MODES}")
    if format.lower() not in {"png"}:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported format: {format!r}. Change tiles are PNG only: lossy "
                "WebP blends the 0/1 boundary into colours that are not on the legend."
            ),
        )

    size = tilesize if 0 < tilesize <= MAX_TILE_SIZE else DEFAULT_TILE_SIZE
    a_target = resolve_tile_target(a_url)
    b_target = resolve_tile_target(b_url)

    group_a, group_b, note = shared_change_groups(
        a_target,
        b_target,
        zoom=z,
        tile_size=size,
        explicit_a=a_group,
        explicit_b=b_group,
    )
    if note:
        logger.debug("change tile z%d/%d/%d: %s", z, x, y, note)

    before = _read_tile(a_target, a_variable, group_a, a_sel, z, x, y, size)
    after = _read_tile(b_target, b_variable, group_b, b_sel, z, x, y, size)

    headers: dict[str, str] = {"Cache-Control": cache_control_from_env()}

    if before is None or after is None:
        # One side does not cover this tile. Serving transparency beats a 500: the
        # pair can legitimately have different extents, and Leaflet renders a broken
        # tile (a hard-edged grey square) for anything that is not a 200.
        headers["X-Geoaicubes-Change-Empty"] = "out-of-bounds"
        return Response(
            content=_encode(np.zeros((size, size), dtype=np.uint8)),
            media_type="image/png",
            headers=headers,
        )

    a_arr, a_mask = _plane(before, a_target, a_variable)
    b_arr, b_mask = _plane(after, b_target, b_variable)

    if a_arr.shape != b_arr.shape:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Sides read to different shapes ({a_arr.shape} vs {b_arr.shape}); "
                "pass a_group/b_group explicitly, or diff stores on one grid."
            ),
        )

    # A pixel is comparable only where both sides carried data AND neither is a
    # background class. The class rasters have no _FillValue, so the metadata read in
    # `background_values` is the only way to know - without it, "newly mapped" would
    # be reported as "reclassified" across most of the AOI.
    ignore_values = (
        list(ignore) if ignore is not None else _background_union(a_target, a_variable)
    )
    comparable = a_mask & b_mask & ~_is_background(a_arr, ignore_values)
    comparable &= ~_is_background(b_arr, ignore_values)

    data, mask = change_mask(a_arr, b_arr, valid=comparable, mode=mode, tol=tol)

    headers["X-Geoaicubes-Change-Comparable"] = f"{int(np.count_nonzero(mask))}"
    headers["X-Geoaicubes-Change-Changed"] = f"{int(np.count_nonzero(data))}"
    if note:
        headers["X-Geoaicubes-Change-Levels"] = note

    return Response(
        content=_encode(data, mask, mode=mode),
        media_type="image/png",
        headers=headers,
    )


def shared_change_groups(
    a_target: str,
    b_target: str,
    *,
    zoom: int,
    tile_size: int,
    prefer: str = "finer",
    explicit_a: str | None = None,
    explicit_b: str | None = None,
) -> tuple[str | None, str | None, str]:
    """Pyramid groups to read both sides from, plus a note when they cannot match.

    Diffing two stores read at different ground resolutions marks every class
    boundary as changed: the same polygon edge lands one output pixel apart on the two
    sides. So the aim is one shared **ground resolution**, not one shared name.

    Matching by level *name* would be wrong and quietly so: ``overviews/L8`` is 8 m in
    ``cobertes`` (L0 1 m) but 2 m in ``orto`` (L0 0.25 m). This picks the pair whose
    resolutions are closest, among levels fine enough not to be upsampled, and reports
    the residual mismatch in the returned note instead of hiding it.

    For same-family pairs - ``cobertes`` 2023 vs 2024, RF vs UNet predictions - the
    ladders are identical, so the ratio is exactly 1 and the note is empty.
    """
    if explicit_a is not None or explicit_b is not None:
        return explicit_a, explicit_b, "explicit groups"

    target = tile_resolution_m(zoom, tile_size)
    pair_a, pair_b, ratio = _closest_resolution_pair(a_target, b_target, target)

    if pair_a is None or pair_b is None:
        # No usable ladder on at least one side: let each reader read the base array.
        return None, None, ""

    note = ""
    if ratio > 1.0 + _RESOLUTION_TOLERANCE:
        note = (
            f"resolutions {pair_a.resolution:g} m vs {pair_b.resolution:g} m; "
            "class boundaries may read as change"
        )
    return pair_a.group, pair_b.group, note


#: Relative resolution difference above which a pair is reported as mismatched. 5 %
#: absorbs float noise in the ``spatial:transform`` values, nothing more.
_RESOLUTION_TOLERANCE = 0.05


def _closest_resolution_pair(
    a_target: str, b_target: str, target: float
) -> tuple[Level | None, Level | None, float]:
    """Levels from each store whose ground resolutions are closest to each other.

    Candidates are the levels no coarser than *target* (so the renderer downsamples
    rather than upsamples); when a store has none that fine, its finest is used.

    The ratio is minimised first, then - among pairs whose ratio is within
    :data:`_RESOLUTION_TOLERANCE` of the best - the coarsest pair wins. Without that
    second step a cross-family pair would always choose the finest levels, because
    1 m vs 2 m is a closer ratio than 8 m vs 16 m, and read 60x the pixels to do it.
    """
    candidates_a = _candidates(a_target, target)
    candidates_b = _candidates(b_target, target)
    if not candidates_a or not candidates_b:
        return None, None, 1.0

    scored: list[tuple[float, float, Level, Level]] = []
    for level_a in candidates_a:
        for level_b in candidates_b:
            ratio = max(level_a.resolution, level_b.resolution) / max(
                min(level_a.resolution, level_b.resolution), 1e-9
            )
            cost = level_a.resolution + level_b.resolution
            scored.append((ratio, cost, level_a, level_b))

    best_ratio = min(ratio for ratio, _cost, _a, _b in scored)
    acceptable = [
        row for row in scored if row[0] <= best_ratio * (1.0 + _RESOLUTION_TOLERANCE)
    ]
    # Coarsest accepted pair: fewest source pixels for the same closeness. `cost` is
    # the resolution *sum*, so coarser means larger - maximize it, do not minimize.
    _ratio, _cost, level_a, level_b = max(acceptable, key=lambda row: row[1])
    chosen_ratio = max(level_a.resolution, level_b.resolution) / max(
        min(level_a.resolution, level_b.resolution), 1e-9
    )
    return level_a, level_b, chosen_ratio


def _candidates(target: str, tile_resolution: float) -> list[Level]:
    """Levels to consider for one store, finest first, base excluded when possible."""
    levels = [lv for lv in store_levels(target) if lv.resolution > 0]
    if not levels:
        return []
    fine_enough = [lv for lv in levels if lv.resolution <= tile_resolution]
    candidates = fine_enough or [min(levels, key=lambda lv: lv.resolution)]
    # A base-array level (group=None) is a legitimate candidate - it is the finest
    # data a store has - so group=None entries stay in the list.
    return candidates


def _read_tile(
    target: str,
    variable: str,
    group: str | None,
    sel: list[str] | None,
    z: int,
    x: int,
    y: int,
    size: int,
) -> ImageData | None:
    """One tile, or ``None`` when it falls outside this store's coverage.

    ``reproject_method="nearest"`` is not cosmetic: bilinear would invent class values
    between neighbouring codes, and every invented value differs from the other side.
    """
    try:
        reader = LevelAwareReader(target, variable, group=group, sel=sel)
    except KeyError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Variable {variable!r} not found in {target}: {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot open {target!r} ({variable}): {exc}",
        ) from exc

    try:
        with reader:
            return reader.tile(x, y, z, tilesize=size, reproject_method="nearest")
    except TileOutsideBounds:
        return None
    except ValueError as exc:
        # get_variable raises on a malformed `sel` expression.
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _plane(
    image: ImageData, target: str, variable: str
) -> tuple[np.ndarray, np.ndarray]:
    """First band as a 2-D array plus a bool mask.

    Only band 0 is compared. A change map over an RGB or multi-band raster has no
    single meaning ("did red change, or blue?"), so the contract is explicit: the
    first band of whatever ``sel``/``bidx`` the caller implied. Class rasters are
    single-band, which is the intended use.
    """
    array = image.array
    if array.ndim == 3:
        data = np.asarray(array.data[0])
        mask = np.ma.getmaskarray(array)[0]
    else:
        data = np.asarray(array.data)
        mask = np.ma.getmaskarray(array)
    if data.ndim != 2:
        raise HTTPException(
            status_code=400,
            detail=f"{target} ({variable}) is not single-band; change needs one band",
        )
    return data, ~mask


def _background_union(target: str, variable: str) -> list[float]:
    """Read the store's own 'no data' codes; ``[]`` when it declares none.

    Opens through ``titiler.xarray.io.open_zarr`` - the same opener both readers use -
    so a local path and an ``s3://`` URI behave identically and the metadata comes
    from the dataset that is already cached for the tile reads. Anything else
    (an S3 store opened with plain ``xr.open_zarr``) fails, and a silent ``[]`` here
    means background pixels are reported as change across the whole AOI.
    """
    try:
        from titiler.xarray.io import open_zarr

        from geoaicubes.io.render import background_values

        ds = open_zarr(target)
        if variable not in ds.data_vars:
            return []
        return background_values(ds[variable])
    except Exception:
        logger.warning(
            "could not read background values for %s; every pixel will be compared",
            target,
            exc_info=True,
        )
        return []


def _is_background(array: np.ndarray, values: list[float]) -> np.ndarray:
    out = np.zeros(array.shape, dtype=bool)
    for value in values:
        out |= array == value
    return out


def _encode(
    data: np.ndarray,
    mask: np.ndarray | None = None,
    *,
    mode: str = MODE_CHANGED,
) -> bytes:
    """PNG bytes for a 0/1 raster, transparent wherever ``mask`` is 0."""
    alpha = mask if mask is not None else np.full(data.shape, 255, dtype=np.uint8)
    image = ImageData(data[None].astype(np.uint8), alpha_mask=alpha)
    return image.render(img_format="PNG", colormap=COLORMAPS[mode])


__all__ = [
    "CHANGE_MOUNT_PREFIX",
    "COLORMAPS",
    "router",
    "shared_change_groups",
]
