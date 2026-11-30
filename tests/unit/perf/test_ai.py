"""AI data-path scenarios: split correctness and path equivalence.

Two properties matter more than the timings:

1. ``split_spatial`` must actually hold data back. A block size larger than the
   sampling window collapses to one block and an empty validation set, which
   looks fine until someone reports an untested validation score.
2. The point-by-point and batched extraction paths must return identical
   feature rows **in the same order**. Grouping by date reorders rows, so a
   naive comparison of hashes reports a false correctness failure.
"""

from __future__ import annotations

import numpy as np
import pytest

from geoaicubes.perf.scenarios.ai import (
    CHIP_SIZE,
    RF_BANDS,
    PixelSample,
    build_chip_list,
    build_pixel_samples,
    split_spatial,
)


def _samples(n: int = 120, seed: int = 0) -> tuple[PixelSample, ...]:
    return build_pixel_samples(
        y0=900,
        x0=1500,
        height=256,
        width=256,
        positions=(0, 1, 2, 3, 4),
        count=n,
        seed=seed,
    )


def test_pixel_samples_are_reproducible() -> None:
    assert _samples(40, seed=3) == _samples(40, seed=3)


def test_pixel_samples_respect_the_window() -> None:
    for s in _samples(50):
        assert 900 <= s.y < 1156
        assert 1500 <= s.x < 1756


def test_split_produces_both_sides() -> None:
    """A block larger than the window yields an empty validation set."""
    train, valid = split_spatial(_samples(120))
    assert train, "train side is empty"
    assert valid, "validation side is empty - block too large for the window"


def test_split_is_spatially_disjoint() -> None:
    train, valid = split_spatial(_samples(120), block=64)
    train_blocks = {(s.y // 64, s.x // 64) for s in train}
    valid_blocks = {(s.y // 64, s.x // 64) for s in valid}
    assert not (train_blocks & valid_blocks), "blocks leak across the split"


def test_split_preserves_every_sample() -> None:
    samples = _samples(120)
    train, valid = split_spatial(samples)
    assert len(train) + len(valid) == len(samples)


def test_split_degenerate_input_is_safe() -> None:
    one = (PixelSample(y=900, x=1500, time_pos=0),)
    train, valid = split_spatial(one)
    assert train == one and valid == ()


def test_chip_list_is_reproducible_and_in_bounds() -> None:
    chips = build_chip_list(
        y0=900, x0=1500, height=256, width=256, positions=(0, 1), count=8
    )
    assert chips == build_chip_list(
        y0=900, x0=1500, height=256, width=256, positions=(0, 1), count=8
    )
    for _t, y, x in chips:
        assert y + CHIP_SIZE <= 1156
        assert x + CHIP_SIZE <= 1756


def test_rf_bands_include_both_ndvi_inputs() -> None:
    """A feature table without RED and NIR cannot express NDVI."""
    from geoaicubes.perf.manifest import S2_NIR, S2_RED

    assert S2_RED in RF_BANDS
    assert S2_NIR in RF_BANDS


@pytest.mark.integration
def test_point_and_batched_paths_return_identical_rows(tmp_path) -> None:
    """Same samples, same order, same values — only the read pattern differs."""
    import xarray as xr

    from geoaicubes.perf.readers import READERS
    from geoaicubes.perf.scenarios import PROFILES
    from geoaicubes.perf.scenarios.ai import run_a1

    path = tmp_path / "s2.zarr"
    rng = np.random.default_rng(0)
    data = rng.integers(1, 3000, (4, 10, 128, 128)).astype("uint16")
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": np.arange(4),
            "bands": np.array(
                ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"]
            ),
            "y": np.arange(128.0),
            "x": np.arange(128.0),
        },
    )
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (1, 10, 64, 64), "shards": (1, 10, 128, 128)}},
    )

    samples = build_pixel_samples(
        y0=0, x0=0, height=128, width=128, positions=(0, 1, 2, 3), count=30
    )
    rows = run_a1(
        path,
        PROFILES["s2"],
        READERS["numpy"],
        run_id="t",
        manifest_sha="t",
        backend="local",
        cache="warm",
        samples=samples,
    )
    point, batched = rows[0], rows[1]
    assert point.status == "ok" and batched.status == "ok"
    assert point.result_hash == batched.result_hash, (
        "point and batched paths disagree - check row ordering"
    )
