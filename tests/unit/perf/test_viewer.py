"""Viewer scenario plumbing. Guards the tile argument order, which was wrong.

``XarrayReader.tile`` takes ``(tile_x, tile_y, tile_z)`` — x first, z last.
Passing a slippy-map tuple as ``(z, x, y)`` silently lands the zoom in the y
slot, and morecantile then tries to build a tile matrix for zoom ~3000 and
raises ``OverflowError: cannot convert float infinity to integer``. The failure
looks like a broken dataset, so it is worth a dedicated guard.
"""

from __future__ import annotations

import inspect

import pytest

from geoaicubes.perf.scenarios.viewer import (
    SCREEN_TILES,
    TILE_SIZES,
    VIEW_CENTRE,
    ZOOMS,
    TileRequest,
    _tile_for,
)


def test_tile_request_field_order_is_z_xy() -> None:
    req = TileRequest(z=13, x=4151, y=3048)
    assert (req.z, req.x, req.y) == (13, 4151, 3048)


def test_tile_for_returns_a_valid_tile() -> None:
    req = _tile_for(*VIEW_CENTRE, 13)
    assert 0 <= req.z <= 24
    assert req.x >= 0 and req.y >= 0


@pytest.mark.parametrize("zoom", ZOOMS)
def test_zoom_is_within_the_tms_range(zoom: int) -> None:
    """A zoom outside 0..24 makes morecantile synthesise a matrix and fail."""
    assert 0 <= zoom <= 24


def test_reader_tile_signature_is_x_y_z() -> None:
    """If this ordering changes upstream, our keyword calls stay correct."""
    from rio_tiler.io.xarray import XarrayReader

    params = list(inspect.signature(XarrayReader.tile).parameters)
    assert params[1:4] == ["tile_x", "tile_y", "tile_z"]


def test_tile_sizes_cover_both_ui_conventions() -> None:
    assert TILE_SIZES == (256, 512)
    assert SCREEN_TILES[256] > SCREEN_TILES[512]


def test_screen_tile_counts_are_plausible() -> None:
    """A 1920x1080 viewport is ~40 tiles at 256 px and ~12 at 512 px."""
    assert 30 <= SCREEN_TILES[256] <= 50
    assert 8 <= SCREEN_TILES[512] <= 20


def test_tile_call_uses_keywords_not_positional_order() -> None:
    """Regression: reader.tile(z, x, y) crashes with OverflowError.

    Positional order is (x, y, z). A (z, x, y) call puts the zoom in the y slot
    and morecantile then divides by an underflowed scale, producing
    ``OverflowError: cannot convert float infinity to integer`` from inside
    a tile-matrix lookup — which reads like a corrupt dataset.

    V5's tile calls live in ``_run_v5_for_size`` since the per-tile-size reader split;
    checking only ``run_v5`` would pass vacuously.
    """
    import inspect

    from geoaicubes.perf.scenarios import viewer

    source = inspect.getsource(viewer.run_v1)
    assert "tile_x=" in source and "tile_z=" in source, (
        "run_v1 must call reader.tile with keyword arguments"
    )

    source_v5 = inspect.getsource(viewer._run_v5_for_size)
    assert "tile_x=" in source_v5 and "tile_z=" in source_v5, (
        "_run_v5_for_size must call reader.tile with keyword arguments"
    )


def test_run_dir_name_convention() -> None:
    """<hypothesis>-<workload>-<local|cloud>, stable across endpoints."""
    from geoaicubes.perf.env import BackendEnv
    from geoaicubes.perf.runner import run_dir_name

    local = BackendEnv(kind="local", label="local")
    cloud = BackendEnv(kind="s3", label="s3")

    assert run_dir_name("io", local) == "baseline-io-local"
    assert run_dir_name("io", cloud) == "baseline-io-cloud"
    assert run_dir_name("ai", local) == "baseline-ai-local"
    assert run_dir_name("ai", local) == "baseline-ai-local"
    assert run_dir_name("viz", cloud) == "baseline-viz-cloud"
    assert run_dir_name("ndvi", local) == "baseline-ndvi-local"

    # A candidate hypothesis must not overwrite the baseline.
    assert run_dir_name("ai", cloud, hypothesis="timechunk4") == "timechunk4-ai-cloud"


def test_workloads_cover_the_three_named_questions() -> None:
    from geoaicubes.perf.runner import WORKLOADS

    assert {"io", "viz", "ai", "ndvi"} <= WORKLOADS.keys()
    assert WORKLOADS["viz"]["scenarios"] == ("V1", "V5")
    assert WORKLOADS["ai"]["scenarios"] == ("A1", "A2")
    assert WORKLOADS["ndvi"]["scenarios"] == ("I3",)
