"""Unit tests for coarse-to-fine patch feature extraction."""

from __future__ import annotations

import numpy as np

from geoaicubes.processing.labels import array_block_reader, sample_balanced_classes
from geoaicubes.processing.patches import (
    coarse_to_fine_window,
    extract_patch_features,
    patch_feature_names,
    volume_block_reader,
)


def test_coarse_to_fine_window() -> None:
    sy, sx = coarse_to_fine_window(10, 20, scale=4, patch_size=4)
    assert sy == slice(40, 44)
    assert sx == slice(80, 84)


def test_extract_patch_features() -> None:
    grid = np.array([[1, 1], [2, 2]], dtype=np.uint8)
    samples = sample_balanced_classes(
        array_block_reader(grid),
        grid.shape,
        [1, 2],
        n_per_class=1,
        seed=0,
        progress=False,
    )
    volume = np.arange(2 * 8 * 8, dtype=np.uint8).reshape(2, 8, 8)
    feats = extract_patch_features(
        volume_block_reader(volume),
        samples,
        scale=4,
        patch_size=4,
        n_channels=2,
        group_tile=2,
        max_workers=1,
        progress=False,
    )
    assert feats.shape == (2, len(patch_feature_names(n_channels=2, patch_size=4)))
