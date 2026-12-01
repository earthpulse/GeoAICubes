"""Block-grouping for chip loading: correctness first, request count second."""

from __future__ import annotations

import numpy as np
import pytest

from geoaicubes.io.block_reader import (
    _bbox_fits,
    load_chips,
    plan_blocks,
    plan_summary,
)

CHIP = 32


@pytest.fixture
def cube() -> tuple[np.ndarray, object]:
    """A 4-date, 2-band, 256x256 reference cube with distinguishable chips."""
    import xarray as xr

    rng = np.random.default_rng(0)
    data = rng.integers(0, 4000, (4, 2, 256, 256)).astype("uint16")
    da = xr.DataArray(
        data,
        dims=("time", "bands", "y", "x"),
        coords={
            "time": np.arange(4),
            "bands": ["B04", "B08"],
            "y": np.arange(256.0),
            "x": np.arange(256.0),
        },
    )
    return data, da


def _grid(
    time_pos: int, rows: int, cols: int, step: int = CHIP
) -> list[tuple[int, int, int]]:
    return [(time_pos, r * step, c * step) for r in range(rows) for c in range(cols)]


def test_single_block_for_a_contiguous_grid() -> None:
    chips = _grid(0, 4, 4)
    plans = plan_blocks(chips, chip_size=CHIP, block_size=128)
    assert len(plans) == 1
    plan = plans[0]
    assert (plan.y0, plan.x0) == (0, 0)
    assert (plan.height, plan.width) == (128, 128)
    assert set(plan.chips) == set(chips)


def test_block_size_forces_splitting() -> None:
    chips = _grid(0, 4, 4)
    plans = plan_blocks(chips, chip_size=CHIP, block_size=CHIP * 2)
    assert len(plans) > 1
    for plan in plans:
        assert plan.height <= CHIP * 2
        assert plan.width <= CHIP * 2


def test_per_block_caps_chips_per_read() -> None:
    chips = _grid(0, 4, 4)
    plans = plan_blocks(chips, chip_size=CHIP, block_size=1024, per_block=3)
    assert all(len(p.chips) <= 3 for p in plans)
    assert sum(len(p.chips) for p in plans) == len(chips)


def test_dates_never_share_a_block() -> None:
    chips = _grid(0, 2, 2) + _grid(1, 2, 2)
    plans = plan_blocks(chips, chip_size=CHIP, block_size=1024)
    assert len(plans) == 2
    assert {p.time_pos for p in plans} == {0, 1}


def test_bounds_clip_an_out_of_range_chip() -> None:
    """A chip past the edge must clip, not read out of bounds."""
    chips = [(0, 240, 240)]  # 240 + 32 > 256
    plans = plan_blocks(chips, chip_size=CHIP, block_size=1024, bounds=(256, 256))
    assert len(plans) == 1
    plan = plans[0]
    assert plan.y0 + plan.height <= 256
    assert plan.x0 + plan.width <= 256


def test_bbox_fits_respects_block_size() -> None:
    assert _bbox_fits([(0, 0, 0), (0, 32, 32)], CHIP, 128)
    assert not _bbox_fits([(0, 0, 0), (0, 128, 128)], CHIP, 128)


def test_invalid_sizes_raise() -> None:
    with pytest.raises(ValueError, match="positive"):
        plan_blocks([(0, 0, 0)], chip_size=0, block_size=128)
    with pytest.raises(ValueError, match="must be >="):
        plan_blocks([(0, 0, 0)], chip_size=128, block_size=64)


@pytest.mark.parametrize("block_size", [64, 128, 256])
def test_load_chips_matches_per_chip_reads(cube, block_size: int) -> None:
    """The whole point: same pixels, fewer requests."""
    data, da = cube
    chips = _grid(0, 4, 4)

    got = load_chips(da, chips, chip_size=CHIP, block_size=block_size, bands=[0, 1])
    for time_pos, y, x in chips:
        expected = data[time_pos, :, y : y + CHIP, x : x + CHIP]
        np.testing.assert_array_equal(got[(time_pos, y, x)], expected)


def test_load_chips_preserves_input_order(cube) -> None:
    _data, da = cube
    chips = [(0, 96, 0), (0, 0, 0), (0, 32, 32)]
    got = load_chips(da, chips, chip_size=CHIP, block_size=256, bands=[0])
    assert list(got) == chips


def test_load_chips_without_bands_returns_2d(cube) -> None:
    """A bandless array gives 2-D chips; a banded array demands a selection."""
    _data, da = cube
    bandless = da.isel(bands=0, drop=True)
    got = load_chips(bandless, [(0, 0, 0)], chip_size=CHIP, block_size=256)
    assert got[(0, 0, 0)].shape == (CHIP, CHIP)


def test_load_chips_requires_bands_for_multiband(cube) -> None:
    _data, da = cube
    with pytest.raises(ValueError, match="bands must be given"):
        load_chips(da, [(0, 0, 0)], chip_size=CHIP, block_size=256)


def test_load_chips_handles_edge_chips(cube) -> None:
    _data, da = cube
    chips = [(0, 256 - CHIP, 256 - CHIP), (0, 0, 0)]
    got = load_chips(da, chips, chip_size=CHIP, block_size=256, bands=[0])
    assert got[(0, 0, 0)].shape == (1, CHIP, CHIP)
    # A chip that exactly fits still returns a full chip.
    assert got[(0, 256 - CHIP, 256 - CHIP)].shape == (1, CHIP, CHIP)


def test_plan_summary_reports_counts() -> None:
    plans = plan_blocks(_grid(0, 2, 2), chip_size=CHIP, block_size=1024)
    summary = plan_summary(plans)
    assert summary["blocks"] == 1
    assert summary["chips"] == 4
    assert summary["times"] == 1
    assert summary["max_block_side"] == 64


def test_empty_chip_list_plans_nothing() -> None:
    assert plan_blocks([], chip_size=CHIP, block_size=128) == []
