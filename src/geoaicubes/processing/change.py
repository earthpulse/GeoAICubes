"""Pixel-level change between two aligned rasters (storage-agnostic).

This is the one implementation of "did this pixel change". It is consumed twice:

* the API serves it as an interactive 0/1 tile (``api/change_tiles.py``), so the viewer
  can diff any two layers, dates or band selections;
* the D2.2 change-map build materialises it into a Zarr/COG, which is the artifact that
  goes into the STAC catalog.

Keeping it here - rather than inside the tile route - is what stops the two from
drifting apart.

Two failure modes this module deliberately owns
-----------------------------------------------
**A background class is not a class.** The demo class rasters record
``0: "No data / background"`` and carry no ``_FillValue``/``nodata`` attribute, so
rio-tiler's mask is fully opaque and a naive ``a != b`` flags every pixel one year
mapped and the other did not. In the demo AOI that dominates the real signal. Callers
pass ``valid`` computed from :func:`geoaicubes.io.render.background_values`; nothing
here guesses.

**Exact equality is for categorical data only.** ``tol=0`` is right for a class pair
(RF vs UNet, 2023 vs 2024). A continuous pair needs a tolerance or sensor noise marks
the whole tile as changed. ``tol`` compares in float64: uint8 subtraction wraps, so
``|1 - 3|`` computed in the storage dtype would be 254 and every pixel would change.

Grid alignment is the caller's problem, and not a small one: two sides read at
different ground resolutions put class boundaries a pixel or two apart and every such
pixel reads as change. ``api/change_tiles.py`` resolves one shared level for both
readers for exactly that reason.
"""

from __future__ import annotations

import numpy as np

#: ``1`` where the two rasters differ, ``0`` elsewhere.
MODE_CHANGED = "changed"
#: ``1`` where they agree - useful for QA ("what did the model keep?").
MODE_SAME = "same"

MODES: tuple[str, ...] = (MODE_CHANGED, MODE_SAME)


def change_mask(
    before: np.ndarray,
    after: np.ndarray,
    *,
    valid: np.ndarray | None = None,
    mode: str = MODE_CHANGED,
    tol: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """2-D ``uint8`` change raster and its alpha mask.

    Parameters
    ----------
    before, after
        Same-shape 2-D arrays, already warped onto one grid (one map tile).
    valid
        2-D bool, True where both sides carry real data. ``None`` means "everywhere",
        which is only correct for rasters with no background class.
    mode
        :data:`MODE_CHANGED` or :data:`MODE_SAME`.
    tol
        Absolute tolerance; ``0`` means exact equality.

    Returns
    -------
    (data, mask)
        ``data`` holds 0/1 and is what a colormap keys on. ``mask`` is 0 wherever the
        pixel could not be compared, so the tile is transparent there instead of
        claiming "unchanged".

    Raises
    ------
    ValueError
        Shape mismatch, unknown mode, or a ``valid`` array of the wrong shape - all
        three are programming errors, not data conditions.
    """
    a = np.asarray(before)
    b = np.asarray(after)
    if a.shape != b.shape:
        msg = (
            f"shape mismatch: {a.shape} vs {b.shape}. Both sides must be read on "
            "one grid; see api/change_tiles.py for how the shared level is chosen."
        )
        raise ValueError(msg)
    if mode not in MODES:
        msg = f"mode must be one of {MODES}, got {mode!r}"
        raise ValueError(msg)

    same = _same_values(a, b, tol)

    if valid is None:
        keep = np.ones(a.shape, dtype=bool)
    else:
        keep = np.asarray(valid, dtype=bool)
        if keep.shape != a.shape:
            msg = f"valid shape {keep.shape} does not match data {a.shape}"
            raise ValueError(msg)

    selected = (same if mode == MODE_SAME else ~same) & keep
    return selected.astype(np.uint8), (keep.astype(np.uint8) * 255)


def _same_values(a: np.ndarray, b: np.ndarray, tol: float) -> np.ndarray:
    """Elementwise equality, NaN-aware, without wrapping on integer subtraction."""
    if tol <= 0:
        same = a == b
    else:
        # float64 on purpose: uint8 - uint8 wraps, so a coarse tolerance computed in
        # the storage dtype would call almost everything changed.
        same = np.abs(a.astype(np.float64) - b.astype(np.float64)) <= tol
    if np.issubdtype(a.dtype, np.floating) or np.issubdtype(b.dtype, np.floating):
        # NaN never compares equal, but "nodata on both sides" is the same pixel.
        same = same | (np.isnan(a) & np.isnan(b))
    return same


def changed_fraction(
    before: np.ndarray,
    after: np.ndarray,
    *,
    valid: np.ndarray | None = None,
    tol: float = 0.0,
) -> float:
    """Share of comparable pixels that differ; ``0.0`` when nothing is comparable.

    Exists for the materialised change map and for tests, where "37 % of the AOI
    changed" is the number worth reporting and a tile image is not.
    """
    data, mask = change_mask(before, after, valid=valid, tol=tol)
    comparable = int(np.count_nonzero(mask))
    if comparable == 0:
        return 0.0
    return float(np.count_nonzero(data)) / comparable


__all__ = [
    "MODES",
    "MODE_CHANGED",
    "MODE_SAME",
    "change_mask",
    "changed_fraction",
]
