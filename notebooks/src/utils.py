from __future__ import annotations

import numpy as np
import xarray as xr
from collections.abc import Mapping, Sequence
from typing import TypedDict

# Half-open index ranges on the coarse grid: (y0, y1, x0, x1).
IndexRect = tuple[int, int, int, int]


class ValBox(TypedDict):
    """Validation region in projected map coordinates (demo: EPSG:25831)."""

    xmin: float
    xmax: float
    ymin: float
    ymax: float


def parse_val_box(box: ValBox | Mapping[str, float]) -> tuple[float, float, float, float]:
    try:
        xmin = float(box["xmin"])
        xmax = float(box["xmax"])
        ymin = float(box["ymin"])
        ymax = float(box["ymax"])
    except KeyError as exc:
        raise ValueError("val box must have xmin, xmax, ymin, ymax") from exc
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    return xmin, xmax, ymin, ymax


def grid_coords(cob_da: xr.DataArray) -> tuple[np.ndarray, np.ndarray]:
    if "x" not in cob_da.coords or "y" not in cob_da.coords:
        raise ValueError("cube DataArray must have x and y coordinates")
    return np.asarray(cob_da.x.values), np.asarray(cob_da.y.values)


def geo_box_to_index_rect(
    xs: np.ndarray,
    ys: np.ndarray,
    xmin: float,
    xmax: float,
    ymin: float,
    ymax: float,
) -> IndexRect | None:
    """Pixels whose centers fall inside the map box → half-open y/x index ranges."""
    xi = np.flatnonzero((xs >= xmin) & (xs <= xmax))
    yi = np.flatnonzero((ys >= ymin) & (ys <= ymax))
    if xi.size == 0 or yi.size == 0:
        return None
    return int(yi.min()), int(yi.max()) + 1, int(xi.min()), int(xi.max()) + 1


def index_rects_from_val_boxes(
    cob_da: xr.DataArray,
    val_boxes: Sequence[ValBox | Mapping[str, float]],
) -> list[IndexRect]:
    xs, ys = grid_coords(cob_da)
    rects: list[IndexRect] = []
    for box in val_boxes:
        xmin, xmax, ymin, ymax = parse_val_box(box)
        rect = geo_box_to_index_rect(xs, ys, xmin, xmax, ymin, ymax)
        if rect is not None:
            rects.append(rect)
    return rects


def patch_intersects_rect(
    y0: int,
    x0: int,
    label_ps: int,
    rect: IndexRect,
) -> bool:
    iy0, iy1, ix0, ix1 = rect
    y1, x1 = y0 + label_ps, x0 + label_ps
    return y0 < iy1 and y1 > iy0 and x0 < ix1 and x1 > ix0


def patch_intersects_any_rect(
    y0: int,
    x0: int,
    label_ps: int,
    rects: Sequence[IndexRect],
) -> bool:
    return any(patch_intersects_rect(y0, x0, label_ps, r) for r in rects)


def grid_patch_origins(
    h: int,
    w: int,
    label_ps: int,
    rects: Sequence[IndexRect],
    *,
    inside: bool,
) -> list[tuple[int, int]]:
    """Grid-aligned origins; ``inside=True`` keeps patches overlapping val rects."""
    origins: list[tuple[int, int]] = []
    for row in range(h // label_ps):
        for col in range(w // label_ps):
            y0, x0 = row * label_ps, col * label_ps
            hit = patch_intersects_any_rect(y0, x0, label_ps, rects)
            if hit if inside else not hit:
                origins.append((y0, x0))
    return origins


def has_train_origins(
    h: int,
    w: int,
    label_ps: int,
    val_rects: Sequence[IndexRect],
) -> bool:
    max_y = h - label_ps
    max_x = w - label_ps
    if max_y < 0 or max_x < 0:
        return False
    rng = np.random.default_rng(0)
    for _ in range(256):
        y0 = int(rng.integers(0, max_y + 1))
        x0 = int(rng.integers(0, max_x + 1))
        if not patch_intersects_any_rect(y0, x0, label_ps, val_rects):
            return True
    step = max(label_ps, 128)
    for y0 in range(0, max_y + 1, step):
        for x0 in range(0, max_x + 1, step):
            if not patch_intersects_any_rect(y0, x0, label_ps, val_rects):
                return True
    return False