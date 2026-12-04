"""Change detection: the pure diff and the shared-level chooser (D2.2 / D2.1)."""

from __future__ import annotations

import numpy as np
import pytest

from geoaicubes.processing.change import (
    MODE_SAME,
    change_mask,
    changed_fraction,
)


def test_identical_arrays_have_no_change() -> None:
    grid = np.array([[1, 2], [3, 4]], dtype=np.uint8)
    data, mask = change_mask(grid, grid.copy())
    assert data.tolist() == [[0, 0], [0, 0]]
    assert mask.tolist() == [[255] * 2] * 2


def test_changed_pixels_are_one_and_rest_zero() -> None:
    before = np.array([[1, 1], [2, 2]], dtype=np.uint8)
    after = np.array([[1, 5], [2, 2]], dtype=np.uint8)
    data, _mask = change_mask(before, after)
    assert data.tolist() == [[0, 1], [0, 0]]


def test_same_mode_inverts_the_selection() -> None:
    before = np.array([[1, 2]], dtype=np.uint8)
    after = np.array([[1, 9]], dtype=np.uint8)
    data, _mask = change_mask(before, after, mode=MODE_SAME)
    assert data.tolist() == [[1, 0]]


def test_background_pixels_are_excluded_from_the_mask() -> None:
    """``0 -> class`` is newly mapped, not reclassified, and must not read as change."""
    before = np.array([[0, 0, 3]], dtype=np.uint8)
    after = np.array([[7, 0, 8]], dtype=np.uint8)
    valid = np.array([[False, True, True]])
    data, mask = change_mask(before, after, valid=valid)
    assert data.tolist() == [[0, 0, 1]]
    assert mask.tolist() == [[0, 255, 255]]


def test_tolerance_does_not_wrap_on_unsigned_integers() -> None:
    """uint8 subtraction wraps: 1 - 3 is 254, so a naive diff marks everything."""
    before = np.array([[1, 10]], dtype=np.uint8)
    after = np.array([[3, 100]], dtype=np.uint8)
    data, _mask = change_mask(before, after, tol=2.0)
    # |1-3| = 2 <= tol (same); |10-100| = 90 > tol (changed)
    assert data.tolist() == [[0, 1]]


def test_nan_counts_as_the_same_pixel() -> None:
    before = np.array([[np.nan, 1.0]])
    after = np.array([[np.nan, 2.0]])
    data, _mask = change_mask(before, after)
    assert data.tolist() == [[0, 1]]


def test_shape_mismatch_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="shape mismatch"):
        change_mask(np.zeros((2, 2)), np.zeros((3, 3)))


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="mode must be one of"):
        change_mask(np.zeros((2, 2)), np.zeros((2, 2)), mode="sideways")


def test_valid_of_wrong_shape_is_rejected() -> None:
    with pytest.raises(ValueError, match="valid shape"):
        change_mask(np.zeros((2, 2)), np.zeros((2, 2)), valid=np.ones((3, 3), bool))


def test_changed_fraction_ignores_uncoparable_pixels() -> None:
    before = np.array([[1, 1, 0]], dtype=np.uint8)
    after = np.array([[2, 1, 9]], dtype=np.uint8)
    valid = np.array([[True, True, False]])
    # 1 of 2 comparable pixels differs; the third is excluded, not counted as same.
    assert changed_fraction(before, after, valid=valid) == pytest.approx(0.5)


def test_changed_fraction_of_nothing_comparable_is_zero() -> None:
    before = np.array([[1, 2]], dtype=np.uint8)
    after = np.array([[3, 4]], dtype=np.uint8)
    valid = np.array([[False, False]])
    assert changed_fraction(before, after, valid=valid) == 0.0


def test_mask_is_uint8_alpha_not_bool() -> None:
    """ImageData takes an alpha mask; a 0/1 bool would make every pixel 1/255 opaque."""
    _data, mask = change_mask(np.zeros((2, 2)), np.zeros((2, 2)))
    assert mask.dtype == np.uint8
    assert set(np.unique(mask).tolist()) <= {0, 255}
