"""Multichannel patches anchored on a coarse index grid (storage-agnostic)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
import xarray as xr
from tqdm.auto import tqdm

from geoaicubes.processing.labels import ClassPixelSamples

BlockReader3D = Callable[[int, int, int, int], np.ndarray]
"""``read_block(y0, y1, x0, x1)`` returns ``(channels, y0:y1, x0:x1)``."""

type PatchTileGroup = tuple[
    np.ndarray,
    int,
    int,
    int,
    int,
    np.ndarray,
    np.ndarray,
]


def _resolve_max_workers(max_workers: int | None) -> int:
    if max_workers is not None:
        return max(1, max_workers)
    return os.cpu_count() or 1


_CHANNEL_DIM_NAMES = ("band", "bands", "channel", "channels")


def _resolve_channel_dim(da: xr.DataArray, channel_dim: str | None) -> str | None:
    if channel_dim is not None:
        if channel_dim not in da.dims:
            msg = f"channel_dim {channel_dim!r} not in {da.dims}"
            raise ValueError(msg)
        return channel_dim
    for name in _CHANNEL_DIM_NAMES:
        if name in da.dims:
            return name
    return None


def dataarray_block_reader(
    da: xr.DataArray,
    *,
    channel_dim: str | None = None,
) -> BlockReader3D:
    """Build a :data:`BlockReader3D` from a multiband ``(…, y, x)`` DataArray.

    Slabs are returned as ``(channels, y, x)``. When a channel dimension is
    present (``band``, ``bands``, …), it is transposed to the leading axis.
    """
    if "y" not in da.dims or "x" not in da.dims:
        msg = f"expected y and x dimensions, got {da.dims}"
        raise ValueError(msg)
    ch = _resolve_channel_dim(da, channel_dim)

    def read(y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        block = da.isel(y=slice(y0, y1), x=slice(x0, x1))
        if ch is not None:
            block = block.transpose(ch, "y", "x")
            return block.values
        values = block.values
        if values.ndim == 2:
            return values[np.newaxis, ...]
        if values.ndim != 3:
            msg = f"expected 2-D or multiband slab, got shape {values.shape}"
            raise ValueError(msg)
        return values

    return read


def volume_block_reader(volume: np.ndarray) -> BlockReader3D:
    """Build a :data:`BlockReader3D` over ``(channels, height, width)``."""
    vol = np.asarray(volume)
    if vol.ndim != 3:
        msg = f"expected (C, H, W), got shape {vol.shape}"
        raise ValueError(msg)

    def read(y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return vol[:, y0:y1, x0:x1]

    return read


def coarse_to_fine_window(
    y: int,
    x: int,
    *,
    scale: int,
    patch_size: int,
) -> tuple[slice, slice]:
    """Map coarse ``(y, x)`` to a ``patch_size`` window on the fine grid.

    ``scale``: fine pixels per coarse index step on each axis.
    """
    y0, x0 = y * scale, x * scale
    return slice(y0, y0 + patch_size), slice(x0, x0 + patch_size)


def patch_feature_names(*, n_channels: int, patch_size: int) -> list[str]:
    """Names for a flattened ``(channels, patch_size, patch_size)`` chip."""
    return [
        f"c{c}_y{dy}_x{dx}"
        for c in range(n_channels)
        for dy in range(patch_size)
        for dx in range(patch_size)
    ]


def group_patch_reads(
    samples: ClassPixelSamples,
    *,
    scale: int,
    patch_size: int,
    group_tile: int = 128,
) -> list[PatchTileGroup]:
    """Batch sample indices that share one coarse ``group_tile`` cell."""
    y = samples.y
    x = samples.x
    n = len(y)
    tile_y = y // group_tile
    tile_x = x // group_tile
    order = np.lexsort((x, y, tile_x, tile_y))

    groups: list[PatchTileGroup] = []
    i = 0
    while i < n:
        ty, tx = int(tile_y[order[i]]), int(tile_x[order[i]])
        j = i + 1
        while j < n and int(tile_y[order[j]]) == ty and int(tile_x[order[j]]) == tx:
            j += 1
        idx = order[i:j]
        grp_y, grp_x = y[idx], x[idx]
        y_min, y_max = int(grp_y.min()), int(grp_y.max())
        x_min, x_max = int(grp_x.min()), int(grp_x.max())
        yo = y_min * scale
        xo = x_min * scale
        y1 = y_max * scale + patch_size
        x1 = x_max * scale + patch_size
        groups.append((idx, yo, y1, xo, x1, grp_y, grp_x))
        i = j
    return groups


def _extract_one_patch_group(
    group: PatchTileGroup,
    read_block: BlockReader3D,
    scale: int,
    patch_size: int,
) -> tuple[np.ndarray, np.ndarray]:
    idx, yo, y1, xo, x1, grp_y, grp_x = group
    slab = read_block(yo, y1, xo, x1)
    n_feat = slab.shape[0] * patch_size * patch_size
    rows = np.empty((len(idx), n_feat), dtype=slab.dtype)
    for r, (cy, cx) in enumerate(zip(grp_y, grp_x, strict=True)):
        dy = int(cy) * scale - yo
        dx = int(cx) * scale - xo
        rows[r] = slab[:, dy : dy + patch_size, dx : dx + patch_size].reshape(-1)
    return idx, rows


def extract_patch_features(
    read_block: BlockReader3D,
    samples: ClassPixelSamples,
    *,
    scale: int,
    patch_size: int,
    n_channels: int,
    group_tile: int = 128,
    max_workers: int | None = None,
    progress: bool = True,
) -> np.ndarray:
    """Flattened patch features ``(n_samples, n_channels * patch_size**2)``.

    Groups reads on a coarse ``group_tile`` grid. With ``max_workers`` > 1 (default:
    all CPUs), slab reads run in a thread pool.
    """
    n = len(samples.y)
    n_feat = n_channels * patch_size * patch_size
    if n == 0:
        return np.empty((0, n_feat), dtype=np.float32)

    groups = group_patch_reads(
        samples, scale=scale, patch_size=patch_size, group_tile=group_tile
    )
    workers = _resolve_max_workers(max_workers)
    features: np.ndarray | None = None

    def _store(idx: np.ndarray, rows: np.ndarray) -> None:
        nonlocal features
        if features is None:
            features = np.empty((n, rows.shape[1]), dtype=rows.dtype)
        features[idx] = rows

    if workers <= 1:
        iterator: Iterable[PatchTileGroup] = groups
        if progress:
            iterator = tqdm(groups, desc="Orto slabs", unit="slab")
        for group in iterator:
            idx, rows = _extract_one_patch_group(
                group, read_block, scale, patch_size
            )
            _store(idx, rows)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    _extract_one_patch_group, g, read_block, scale, patch_size
                )
                for g in groups
            ]
            completed = as_completed(futures)
            if progress:
                completed = tqdm(
                    completed, total=len(futures), desc="Orto slabs", unit="slab"
                )
            for fut in completed:
                idx, rows = fut.result()
                _store(idx, rows)

    assert features is not None
    return features


def labeled_patch_feature_dataframe(
    samples: ClassPixelSamples,
    features: np.ndarray,
    *,
    n_channels: int,
    patch_size: int,
) -> pd.DataFrame:
    """Training table: ``y``, ``x``, ``label``, and flattened patch columns."""
    names = patch_feature_names(n_channels=n_channels, patch_size=patch_size)
    return pd.DataFrame(
        {"y": samples.y, "x": samples.x, "label": samples.label}
        | {name: features[:, i] for i, name in enumerate(names)}
    )


__all__ = [
    "BlockReader3D",
    "PatchTileGroup",
    "coarse_to_fine_window",
    "dataarray_block_reader",
    "extract_patch_features",
    "group_patch_reads",
    "labeled_patch_feature_dataframe",
    "patch_feature_names",
    "volume_block_reader",
]