"""Balanced sampling and histograms on 2-D class grids (storage-agnostic)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import numpy as np
from tqdm.auto import tqdm

BlockReader2D = Callable[[int, int, int, int], np.ndarray]
"""``read_block(y0, y1, x0, x1)`` returns a 2-D tile ``[y0:y1, x0:x1]``."""


@dataclass(frozen=True)
class ClassPixelSamples:
    """Coarse-grid pixel coordinates and class id per sample."""

    y: np.ndarray
    x: np.ndarray
    label: np.ndarray


def array_block_reader(grid: np.ndarray) -> BlockReader2D:
    """Build a :data:`BlockReader2D` over a materialised ``(height, width)`` array."""
    arr = np.asarray(grid)
    if arr.ndim != 2:
        msg = f"expected 2-D grid, got shape {arr.shape}"
        raise ValueError(msg)

    def read(y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return arr[y0:y1, x0:x1]

    return read


def _block_count(shape: tuple[int, int], chunk_size: int) -> int:
    height, width = shape
    ny = (height + chunk_size - 1) // chunk_size
    nx = (width + chunk_size - 1) // chunk_size
    return ny * nx


def _iter_blocks(
    shape: tuple[int, int],
    chunk_size: int,
) -> Iterator[tuple[int, int, int, int]]:
    height, width = shape
    for y0 in range(0, height, chunk_size):
        y1 = min(y0 + chunk_size, height)
        for x0 in range(0, width, chunk_size):
            x1 = min(x0 + chunk_size, width)
            yield y0, y1, x0, x1


def count_histogram_2d(
    read_block: BlockReader2D,
    shape: tuple[int, int],
    *,
    num_bins: int,
    chunk_size: int = 4096,
) -> np.ndarray:
    """Per-class pixel counts without loading the full grid."""
    counts = np.zeros(num_bins, dtype=np.int64)
    for y0, y1, x0, x1 in _iter_blocks(shape, chunk_size):
        block = read_block(y0, y1, x0, x1)
        counts += np.bincount(block.ravel(), minlength=num_bins)
    return counts


@dataclass
class _ClassReservoir:
    k: int
    rng: np.random.Generator
    n_seen: int = 0
    ys: list[int] = field(default_factory=list)
    xs: list[int] = field(default_factory=list)

    def consider(self, y: int, x: int) -> None:
        self.n_seen += 1
        if len(self.ys) < self.k:
            self.ys.append(y)
            self.xs.append(x)
            return
        j = int(self.rng.integers(0, self.n_seen))
        if j < self.k:
            self.ys[j] = y
            self.xs[j] = x


def sample_balanced_classes(
    read_block: BlockReader2D,
    shape: tuple[int, int],
    class_values: np.ndarray | list[int],
    n_per_class: int,
    *,
    seed: int = 0,
    chunk_size: int = 4096,
    progress: bool = True,
) -> ClassPixelSamples:
    """Up to ``n_per_class`` random ``(y, x)`` pixels per class (reservoir sampling)."""
    classes = [int(c) for c in np.asarray(class_values, dtype=np.int64).tolist()]
    if n_per_class <= 0 or not classes:
        return ClassPixelSamples(
            y=np.array([], dtype=np.int64),
            x=np.array([], dtype=np.int64),
            label=np.array([], dtype=np.int64),
        )
    rng = np.random.default_rng(seed)
    reservoirs = {c: _ClassReservoir(n_per_class, rng) for c in classes}
    n_tiles = _block_count(shape, chunk_size)

    tile_iter: Iterable[tuple[int, int, int, int]] = _iter_blocks(shape, chunk_size)
    tile_pbar = None
    if progress:
        tile_pbar = tqdm(tile_iter, total=n_tiles, desc="Label tiles", unit="tile")
        tile_iter = tile_pbar

    for y0, y1, x0, x1 in tile_iter:
        if tile_pbar is not None:
            tile_pbar.set_postfix_str("reading", refresh=True)
        block = read_block(y0, y1, x0, x1)
        if tile_pbar is not None:
            tile_pbar.set_postfix_str("sampling", refresh=True)

        class_iter: Iterable[int] = classes
        class_pbar = None
        if progress:
            class_pbar = tqdm(
                classes,
                desc="  classes",
                unit="class",
                leave=False,
            )
            class_iter = class_pbar

        for class_id in class_iter:
            ys, xs = np.where(block == class_id)
            for yi, xi in zip(ys, xs, strict=True):
                reservoirs[class_id].consider(y0 + int(yi), x0 + int(xi))

        if class_pbar is not None:
            class_pbar.close()
        if tile_pbar is not None:
            tile_pbar.set_postfix_str("", refresh=True)

    out_y: list[int] = []
    out_x: list[int] = []
    out_label: list[int] = []
    for class_id in classes:
        res = reservoirs[class_id]
        out_y.extend(res.ys)
        out_x.extend(res.xs)
        out_label.extend([class_id] * len(res.ys))

    y = np.asarray(out_y, dtype=np.int64)
    x = np.asarray(out_x, dtype=np.int64)
    label = np.asarray(out_label, dtype=np.int64)
    if len(y) == 0:
        return ClassPixelSamples(y=y, x=x, label=label)

    perm = rng.permutation(len(y))
    return ClassPixelSamples(y=y[perm], x=x[perm], label=label[perm])


def _sample_one_class_from_array(
    class_id: int,
    labels: np.ndarray,
    n_per_class: int,
    seed: int,
) -> tuple[np.ndarray, np.ndarray, int]:
    rng = np.random.default_rng(seed)
    ys, xs = np.where(labels == class_id)
    n_avail = len(ys)
    k = min(n_per_class, n_avail)
    if k == 0:
        return np.array([], dtype=np.int64), np.array([], dtype=np.int64), class_id
    pick = rng.choice(n_avail, size=k, replace=False)
    return ys[pick], xs[pick], class_id


def sample_balanced_from_array(
    labels: np.ndarray,
    class_values: np.ndarray | list[int],
    n_per_class: int,
    *,
    seed: int = 0,
    max_workers: int | None = None,
    progress: bool = True,
) -> ClassPixelSamples:
    """Random ``(y, x)`` per class from a 2-D label array already in memory."""
    grid = np.asarray(labels)
    if grid.ndim != 2:
        msg = f"expected 2-D labels, got shape {grid.shape}"
        raise ValueError(msg)
    classes = [int(c) for c in np.asarray(class_values, dtype=np.int64).tolist()]
    if n_per_class <= 0 or not classes:
        return ClassPixelSamples(
            y=np.array([], dtype=np.int64),
            x=np.array([], dtype=np.int64),
            label=np.array([], dtype=np.int64),
        )

    workers = max(1, max_workers if max_workers is not None else (os.cpu_count() or 1))
    tasks = [(int(c), grid, n_per_class, seed + int(c)) for c in classes]

    out_y: list[int] = []
    out_x: list[int] = []
    out_label: list[int] = []

    if workers <= 1:
        iterator = tasks
        if progress:
            iterator = tqdm(tasks, desc="Sample classes", unit="class")
        for class_id, arr, k, subseed in iterator:
            ys, xs, cid = _sample_one_class_from_array(class_id, arr, k, subseed)
            out_y.extend(ys.tolist())
            out_x.extend(xs.tolist())
            out_label.extend([cid] * len(ys))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_sample_one_class_from_array, c, grid, k, subseed)
                for c, grid, k, subseed in tasks
            ]
            completed = as_completed(futures)
            if progress:
                completed = tqdm(
                    completed, total=len(futures), desc="Sample classes", unit="class"
                )
            for fut in completed:
                ys, xs, class_id = fut.result()
                out_y.extend(ys.tolist())
                out_x.extend(xs.tolist())
                out_label.extend([int(class_id)] * len(ys))

    return ClassPixelSamples(
        y=np.asarray(out_y, dtype=np.int64),
        x=np.asarray(out_x, dtype=np.int64),
        label=np.asarray(out_label, dtype=np.int64),
    )


__all__ = [
    "BlockReader2D",
    "ClassPixelSamples",
    "array_block_reader",
    "count_histogram_2d",
    "sample_balanced_classes",
    "sample_balanced_from_array",
]
