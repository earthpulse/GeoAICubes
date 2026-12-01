"""Per-band statistics so rendering stretches come from data, not from dtype.

The tiler's default stretch is guessed from dtype alone:

    uint8   -> (0, 255)
    uint16  -> (0, 65535)
    float   -> (0, 3000)

Both of those are reflectance assumptions and both are wrong for this project:

* ``nDSM`` is float32 elevation spanning **-7.1 to 22.7 m**. Against ``(0, 3000)``
  every real value lands in the bottom 0.8 % of the range, so the tile renders black.
* ``s2`` is uint16 reflectance peaking well below 65535, so ``(0, 65535)`` renders
  near-black too.

The fix is to compute the distribution once and store it, so ``render.py`` can prefer
measured percentiles over a dtype guess. ``p2``/``p98`` are the right pair: they ignore
both the nodata spike and a handful of extreme outliers, which is what a display
stretch wants.

Scope note: these are whole-store, per-band statistics. For the demo bbox that is
accurate. At planetary scale the distribution is dominated by the commonest land cover
and you would want per-region statistics instead - this module does not pretend to
solve that.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

STATS_ATTR = "geoaicubes_stats"
DEFAULT_PERCENTILES: tuple[float, ...] = (2.0, 98.0)
# Fraction of each band's pixels sampled. Full-store percentiles are exact but slow on
# 40000 Mpix stores; a strided sample of this size is within ~0.1 % of the true value.
SAMPLE_PIXELS = 2_000_000


@dataclass
class BandStats:
    index: int
    label: str = ""
    dtype: str = ""
    minimum: float = 0.0
    maximum: float = 0.0
    mean: float = 0.0
    p2: float = 0.0
    p98: float = 0.0
    valid_count: int = 0
    sampled: int = 0

    @property
    def is_constant(self) -> bool:
        return self.maximum <= self.minimum

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "label": self.label,
            "dtype": self.dtype,
            "min": _round(self.minimum),
            "max": _round(self.maximum),
            "mean": _round(self.mean),
            "p2": _round(self.p2),
            "p98": _round(self.p98),
            "valid_count": self.valid_count,
            "sampled": self.sampled,
        }


@dataclass
class StoreStats:
    store: str
    bands: list[BandStats] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"store": self.store, "bands": [b.as_dict() for b in self.bands]}

    def rescale(self, index: int) -> tuple[float, float] | None:
        """Display stretch for one band, or ``None`` if the band carries no signal."""
        for band in self.bands:
            if band.index == index:
                if band.is_constant:
                    return None
                return (band.p2, band.p98)
        return None


def _round(value: float) -> float:
    if not np.isfinite(value):
        return 0.0
    return float(f"{value:.6g}")


def _sample(da, band: int, time_index: int | None) -> tuple[np.ndarray, int]:
    """Return a strided 1-D sample of one band, plus the true valid count."""
    indexers: dict[str, Any] = {}
    band_dim = next((d for d in ("bands", "band") if d in da.dims), None)
    if band_dim is not None:
        indexers[band_dim] = band
    if time_index is not None and "time" in da.dims:
        indexers["time"] = time_index

    sub = da.isel(indexers) if indexers else da
    shape = sub.shape
    if len(shape) < 2:
        return np.asarray(sub.values).ravel(), int(np.size(sub.values))
    height, width = shape[-2], shape[-1]
    total = height * width
    step = max(1, int(np.sqrt(total / SAMPLE_PIXELS)))
    # Block-mean would smooth the distribution; stride keeps the sample honest, and
    # an offset start avoids always hitting the same origin pixel.
    offset = step // 2
    values = np.asarray(
        sub.isel(y=slice(offset, None, step), x=slice(offset, None, step)).values
    )
    return values.ravel(), total


def compute_store_stats(
    store: Path | str,
    *,
    variable: str = "data",
    time_index: int | None = 0,
    percentiles: tuple[float, ...] = DEFAULT_PERCENTILES,
    max_bands: int = 64,
) -> StoreStats:
    """Sample each band once and record its distribution.

    ``time_index=0`` measures one acquisition rather than all of them, which keeps the
    cost bounded; the distribution between acquisitions of the same sensor is close.
    Use ``time_index=None`` to pool every date at the cost of reading far more.
    """
    import xarray as xr

    path = Path(store)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        if variable not in ds:
            msg = f"{path.name} has no variable {variable!r}"
            raise KeyError(msg)
        da = ds[variable]
        band_dim = next((d for d in ("bands", "band") if d in da.dims), None)
        n_bands = int(da.sizes[band_dim]) if band_dim else 1
        if n_bands > max_bands:
            msg = f"{n_bands} bands exceeds max_bands={max_bands}"
            raise ValueError(msg)

        labels = (
            [str(v) for v in np.asarray(ds[band_dim].values)]
            if band_dim and band_dim in ds.coords
            else ["" for _ in range(n_bands)]
        )

        stats = StoreStats(store=path.name)
        for band in range(n_bands):
            sample, total = _sample(da, band, time_index)
            finite = sample[np.isfinite(sample)]
            if finite.size == 0:
                stats.bands.append(BandStats(index=band, label=labels[band]))
                continue
            p_lo, p_hi = np.percentile(finite, percentiles)
            stats.bands.append(
                BandStats(
                    index=band,
                    label=labels[band],
                    dtype=str(da.dtype),
                    minimum=float(finite.min()),
                    maximum=float(finite.max()),
                    mean=float(finite.mean()),
                    p2=float(p_lo),
                    p98=float(p_hi),
                    valid_count=int(finite.size),
                    sampled=int(total),
                )
            )
            logger.info(
                "%s band %d (%s): p2=%.4g p98=%.4g range=[%.4g, %.4g]",
                path.name,
                band,
                labels[band],
                p_lo,
                p_hi,
                finite.min(),
                finite.max(),
            )
    return stats


def write_stats(
    store: Path | str, stats: StoreStats, *, variable: str = "data"
) -> None:
    """Persist the stats as an attribute on the data array and re-consolidate."""
    import warnings

    import zarr

    path = Path(store)
    group = zarr.open_group(str(path), mode="r+")
    if variable not in group:
        msg = f"{path.name} has no array {variable!r}"
        raise KeyError(msg)
    group[variable].attrs[STATS_ATTR] = json.dumps(stats.as_dict())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        zarr.consolidate_metadata(str(path))
    logger.info("%s: stats written for %d bands", path.name, len(stats.bands))


def read_stats(da) -> dict[int, tuple[float, float]]:
    """``{band_index: (p2, p98)}`` from an xarray variable's attributes.

    Returns ``{}`` when the store has no stats, so callers fall back to their dtype
    default rather than failing.
    """
    raw = da.attrs.get(STATS_ATTR)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[int, tuple[float, float]] = {}
    for band in raw.get("bands", []):
        try:
            lo, hi = float(band["p2"]), float(band["p98"])
            if hi > lo:
                out[int(band["index"])] = (lo, hi)
        except (KeyError, TypeError, ValueError):
            continue
    return out
