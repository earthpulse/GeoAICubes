"""Unit tests for storage-agnostic label grid helpers."""

from __future__ import annotations

import numpy as np

from geoaicubes.processing.labels import (
    array_block_reader,
    count_histogram_2d,
    sample_balanced_classes,
    sample_balanced_from_array,
)


def test_count_histogram_2d() -> None:
    grid = np.array([[1, 1, 2], [1, 0, 2]], dtype=np.uint8)
    counts = count_histogram_2d(
        array_block_reader(grid), grid.shape, num_bins=3, chunk_size=2
    )
    assert counts.tolist() == [1, 3, 2]


def test_sample_balanced_classes() -> None:
    grid = np.array([[1, 1], [2, 2]], dtype=np.uint8)
    samples = sample_balanced_classes(
        array_block_reader(grid),
        grid.shape,
        [1, 2],
        n_per_class=2,
        seed=0,
        progress=False,
    )
    assert len(samples.y) == 4
    assert set(samples.label.tolist()) == {1, 2}


def test_sample_balanced_from_array() -> None:
    grid = np.array([[1, 1], [2, 2]], dtype=np.uint8)
    samples = sample_balanced_from_array(
        grid, [1, 2], n_per_class=2, seed=0, max_workers=1, progress=False
    )
    assert len(samples.y) == 4
