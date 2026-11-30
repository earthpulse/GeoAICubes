"""Manifest freezing: selections must hash stably and stay in bounds."""

from __future__ import annotations

import json

import numpy as np
import pytest

from geoaicubes.perf.manifest import (
    GRID_EXTENT,
    GRID_SPEC,
    MANIFEST_VERSION,
    S2_NIR,
    S2_RED,
    ScenarioManifest,
    Window,
    build_default_manifest,
    crosses_shard,
    fits_one_shard,
    sizes_for,
    valid_s2_positions,
    window_anchor,
)


def _s2_time(n_valid: int = 22, n_total: int = 240) -> np.ndarray:
    """Mirror the real store: n_valid dated steps then NaT padding."""
    out = np.full(n_total, np.datetime64("NaT", "s"), dtype="datetime64[s]")
    offsets = np.arange(n_valid) * np.timedelta64(1, "D")
    out[:n_valid] = offsets + np.datetime64("2024-01-01T00:00:00", "s")
    return out


def test_valid_positions_exclude_nat_padding() -> None:
    positions = valid_s2_positions(_s2_time())
    assert len(positions) == 22
    assert positions[0] == 0
    assert positions[-1] == 21


def test_valid_positions_never_assumes_contiguous_prefix() -> None:
    """Sparse gaps must survive; slice(0, n) would silently include NaT dates."""
    time = _s2_time(n_valid=0)
    time[[3, 7, 19]] = np.datetime64("2024-05-01T00:00:00")
    assert valid_s2_positions(time) == (3, 7, 19)


def test_sha_is_stable_and_sensitive() -> None:
    first = build_default_manifest(_s2_time())
    second = build_default_manifest(_s2_time())
    assert first.sha256() == second.sha256()
    assert len(first.sha256()) == 16

    mutated = ScenarioManifest(
        windows=first.windows,
        fields=first.fields,
        series_positions=first.series_positions[:-1],
    )
    assert mutated.sha256() != first.sha256()


def test_sha_ignores_dict_ordering() -> None:
    manifest = build_default_manifest(_s2_time())
    forward = json.dumps(manifest.to_json(), sort_keys=True)
    backward = json.dumps(
        dict(reversed(list(manifest.to_json().items()))), sort_keys=True
    )
    assert forward == backward


def test_roundtrip_through_disk(tmp_path) -> None:
    manifest = build_default_manifest(_s2_time())
    path = tmp_path / "manifest.json"
    manifest.write(path)
    reloaded = ScenarioManifest.load(path)
    assert reloaded.sha256() == manifest.sha256()
    assert reloaded.version == MANIFEST_VERSION


@pytest.mark.parametrize("grid", sorted(GRID_EXTENT))
def test_windows_fit_inside_their_grid(grid: str) -> None:
    manifest = build_default_manifest(_s2_time())
    height, width = GRID_EXTENT[grid]
    windows = [w for w in manifest.windows if w.grid == grid]
    assert windows, f"no windows for grid {grid}"
    for window in windows:
        assert 0 <= window.y0
        assert window.y0 + window.size <= height
        assert 0 <= window.x0
        assert window.x0 + window.size <= width


@pytest.mark.parametrize("grid", sorted(GRID_EXTENT))
def test_every_grid_covers_every_kind(grid: str) -> None:
    manifest = build_default_manifest(_s2_time())
    kinds = {w.kind for w in manifest.windows if w.grid == grid}
    assert kinds == {"aligned", "chunk_cross", "shard_cross", "edge"}


def test_sizes_respect_each_grid_extent() -> None:
    """s2 is only 1960 px tall, so the 2560 window is correctly excluded."""
    assert sizes_for("orto") == (256, 1024, 2560)
    assert sizes_for("grid1m") == (256, 1024, 2560)
    assert sizes_for("s2") == (256, 1024)
    assert all(size <= 1960 for size in sizes_for("s2"))


@pytest.mark.parametrize("grid", sorted(GRID_SPEC))
@pytest.mark.parametrize("size", (256, 1024))
def test_shard_crossing_windows_really_straddle_an_object(grid: str, size: int) -> None:
    """The shard_cross case only means something if it crosses a shard edge."""
    y0, x0 = window_anchor(grid, "shard_cross", size)
    assert crosses_shard(grid, Window(grid, "shard_cross", y0, x0, size))


@pytest.mark.parametrize("grid", sorted(GRID_SPEC))
@pytest.mark.parametrize("size", (256, 1024))
def test_aligned_windows_stay_inside_one_shard(grid: str, size: int) -> None:
    """When the shard is big enough, the interior probe must not cross a boundary."""
    if not fits_one_shard(grid, size):
        pytest.skip(f"{grid} shard {GRID_SPEC[grid]['shard']} is smaller than {size}")
    y0, x0 = window_anchor(grid, "aligned", size)
    assert not crosses_shard(grid, Window(grid, "aligned", y0, x0, size))


def test_edge_windows_touch_the_far_corner() -> None:
    manifest = build_default_manifest(_s2_time())
    for grid in GRID_EXTENT:
        height, width = GRID_EXTENT[grid]
        edge = next(w for w in manifest.windows if w.grid == grid and w.kind == "edge")
        assert edge.y0 + edge.size == height
        assert edge.x0 + edge.size == width


def test_series_bands_are_red_and_nir() -> None:
    manifest = build_default_manifest(_s2_time())
    assert (S2_RED, S2_NIR) == (2, 6)
    assert manifest.series_bands == (S2_RED, S2_NIR)


def test_fields_are_ordered_and_inside_their_grid() -> None:
    """Field ROIs exist per grid: 1 px at 1 m is 0.1 px at 10 m."""
    manifest = build_default_manifest(_s2_time())
    assert manifest.fields, "no fields on the default manifest"
    for field in manifest.fields:
        height, width = GRID_EXTENT[field.grid]
        assert field.y1 > field.y0 and field.x1 > field.x0
        assert 0 <= field.y0 and field.y1 <= height
        assert 0 <= field.x0 and field.x1 <= width


def test_field_bounds_are_scale_consistent_across_grids() -> None:
    """The same ROI at 10 m must land at 1/10 the pixel offset of the 1 m one."""
    from geoaicubes.perf.manifest import FIELD_BOUNDS

    for name, bounds in FIELD_BOUNDS.items():
        fine = bounds["grid1m"]
        coarse = bounds["s2"]
        for fine_v, coarse_v in zip(fine, coarse, strict=True):
            # 1 m index / 10 == 10 m index, within rounding.
            assert abs(fine_v / 10 - coarse_v) <= 1.5, (
                f"{name}: {fine} and {coarse} are not the same ground area"
            )


def test_fields_for_grid_returns_only_that_grid() -> None:
    from geoaicubes.perf.manifest import fields_for

    for grid, extent in GRID_EXTENT.items():
        for field in fields_for(grid):
            assert field.grid == grid
            assert field.y1 <= extent[0] and field.x1 <= extent[1]


def test_quick_manifest_is_a_strict_subset() -> None:
    from geoaicubes.perf.manifest import build_quick_manifest

    quick = build_quick_manifest(_s2_time())
    full = build_default_manifest(_s2_time())
    assert len(quick.windows) < len(full.windows)
    assert all(w in full.windows for w in quick.windows)
    assert len(quick.series_positions) <= len(full.series_positions)
    # One interior window per grid plus the orto shard-crossing contrast.
    grids = {w.grid for w in quick.windows}
    assert grids == {"orto", "grid1m", "s2"}
    assert all(w.size == 256 for w in quick.windows)


def test_unknown_kind_raises() -> None:
    with pytest.raises(ValueError, match="Unknown window kind"):
        window_anchor("orto", "diagonal", 256)


def test_endpoint_normalisation_tolerates_bad_scheme() -> None:
    """`https:/host` (one slash) appears in real env files; s3fs would reject it."""
    from geoaicubes.config import S3Settings

    assert (
        S3Settings(endpoint_url="https:/s3.example.net").endpoint_url
        == "https://s3.example.net"
    )
    assert (
        S3Settings(endpoint_url="s3.example.net").endpoint_url
        == "https://s3.example.net"
    )
    assert (
        S3Settings(endpoint_url="http://localhost:9000").endpoint_url
        == "http://localhost:9000"
    )
