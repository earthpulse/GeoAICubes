"""Zoom -> level selection, including the cases that look like bugs but are not."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.io.levels import (
    Level,
    clear_level_cache,
    level_cache_info,
    level_from_query,
    select_level,
    tile_resolution_m,
)

BASE = Level(name="L0", group=None, resolution=1.0, factor=1)
L8 = Level(name="L8", group="overviews/L8", resolution=8.0, factor=8)
L64 = Level(name="L64", group="overviews/L64", resolution=64.0, factor=64)


def test_tile_resolution_matches_known_zooms() -> None:
    """z0 is 156543 m/px at the equator; each zoom halves it."""
    assert tile_resolution_m(0) == pytest.approx(156543.03, rel=1e-5)
    assert tile_resolution_m(1) == pytest.approx(78271.52, rel=1e-5)
    assert tile_resolution_m(13) == pytest.approx(19.11, rel=1e-2)


def test_tile_size_halves_resolution() -> None:
    assert tile_resolution_m(13, 512) == pytest.approx(tile_resolution_m(13, 256) / 2)


def test_coarse_zoom_picks_the_coarsest_usable_level() -> None:
    """z10 is 152 m/px, so a 64 m level is the right read."""
    assert select_level([BASE, L8, L64], zoom=10).name == "L64"


def test_mid_zoom_picks_the_finer_level() -> None:
    """z12 is 38 m/px: 64 m would upsample, 8 m will not."""
    assert select_level([BASE, L8, L64], zoom=12).name == "L8"


def test_near_native_zoom_falls_back_to_base() -> None:
    """z16 is 2.4 m/px, finer than any overview."""
    assert select_level([BASE, L8, L64], zoom=16).name == "L0"


def test_store_without_overviews_always_serves_base() -> None:
    assert select_level([BASE], zoom=10).name == "L0"
    assert select_level([BASE], zoom=16).name == "L0"


def test_a_coarse_native_store_never_upsamples() -> None:
    """s2 is natively 10 m, so even z13 (19 m/px) must read the base array.

    Worth pinning: with an 80 m overview, naively picking "the coarsest level that
    exists" would upsample 4x and look wrong. Correct behaviour is L0 here.
    """
    base_10m = Level(name="L0", group=None, resolution=10.0, factor=1)
    overview_80m = Level(name="L8", group="overviews/L8", resolution=80.0, factor=8)
    assert select_level([base_10m, overview_80m], zoom=13).name == "L0"
    assert select_level([base_10m, overview_80m], zoom=10).name == "L8"


def test_cheapest_prefers_the_coarsest_usable_level() -> None:
    assert select_level([BASE, L8, L64], zoom=10, prefer="cheapest").name == "L64"


def test_empty_level_list_raises() -> None:
    with pytest.raises(ValueError, match="no levels"):
        select_level([], zoom=10)


@pytest.fixture
def pyramid(tmp_path):
    """A 1 m store with an 8 m and a 64 m level."""
    path = tmp_path / "pyr.zarr"
    size = 128
    data = np.ones((1, 1, size, size), dtype="uint8")
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": 4600000 - np.arange(size) - 0.5,
            "x": 500000 + np.arange(size) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": "500000 1.0 0.0 4600000 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    for factor in (8, 64):
        n = size // factor
        sub = xr.Dataset(
            {"data": (("time", "bands", "y", "x"), np.ones((1, 1, n, n), "uint8"))},
            coords={
                "time": [np.datetime64("2024-01-01")],
                "bands": ["a"],
                "y": 4600000 - np.arange(n) * factor - factor / 2,
                "x": 500000 + np.arange(n) * factor + factor / 2,
            },
        )
        sub["spatial_ref"] = xr.DataArray(
            0,
            attrs={
                "GeoTransform": f"500000 {factor} 0.0 4600000 0.0 -{factor}",
            },
        )
        sub.to_zarr(
            path,
            group=f"overviews/L{factor}",
            mode="a",
            zarr_format=3,
            consolidated=False,
        )
    import zarr

    zarr.consolidate_metadata(str(path))
    return path


def test_level_from_query_reads_real_resolutions(pyramid) -> None:
    chosen = level_from_query(pyramid, zoom=10)
    assert chosen is not None
    assert chosen.group == "overviews/L64"
    assert chosen.resolution == pytest.approx(64.0)


def test_level_from_query_returns_none_near_native(pyramid) -> None:
    assert level_from_query(pyramid, zoom=17) is None


def test_level_from_query_disabled(pyramid) -> None:
    assert level_from_query(pyramid, zoom=10, enabled=False) is None


def test_level_from_query_without_pyramid(tmp_path) -> None:
    path = tmp_path / "flat.zarr"
    ds = xr.Dataset(
        {"data": (("y", "x"), np.ones((16, 16), dtype="uint8"))},
        coords={"y": 4600000 - np.arange(16) - 0.5, "x": 500000 + np.arange(16) + 0.5},
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    assert level_from_query(path, zoom=10) is None


def test_selection_is_memoised(pyramid) -> None:
    """Recomputing this cost 4.1 ms on a warm store, before every tile render.

    Pinned by counting calls, not by timing: a cache that silently stopped working
    would still be correct, just slow, and a timing assertion would be flaky.
    """
    clear_level_cache()
    level_from_query(pyramid, zoom=10)
    before = level_cache_info().hits
    level_from_query(pyramid, zoom=10)
    level_from_query(pyramid, zoom=10)
    assert level_cache_info().hits == before + 2


def test_clear_level_cache_drops_stale_decisions(pyramid) -> None:
    """A rebuild in the same process must not keep serving the old level choice."""
    level_from_query(pyramid, zoom=10)
    clear_level_cache()
    after = level_cache_info()
    assert after.misses == 0 and after.currsize == 0
    # Still answers correctly from cold.
    assert level_from_query(pyramid, zoom=10).group == "overviews/L64"


def test_disabled_selection_is_never_cached_as_a_result(pyramid) -> None:
    """``enabled=False`` must not memoise ``None`` and poison the enabled path."""
    assert level_from_query(pyramid, zoom=10, enabled=False) is None
    assert level_from_query(pyramid, zoom=10) is not None


def test_tile_size_halves_the_selection_target(pyramid) -> None:
    """A 512 px tile needs half the ground resolution, so it picks a finer level.

    At z11 a 256 px tile is 76 m/px, so the 64 m level is still fine enough; a 512 px
    tile is 38 m/px, where 64 m would upsample and the 8 m level is the right read.
    This is what makes ``zoomOffset: -1`` in the viewer land on the same overview the
    256 px configuration would have chosen.
    """
    from geoaicubes.api.tiles import tile_group_for

    assert tile_group_for(str(pyramid), tile_z=11, tile_size=256) == "overviews/L64"
    assert tile_group_for(str(pyramid), tile_z=11, tile_size=512) == "overviews/L8"


def test_default_tile_size_is_256(pyramid) -> None:
    from geoaicubes.api.tiles import tile_group_for

    assert tile_group_for(str(pyramid), tile_z=11) == tile_group_for(
        str(pyramid), tile_z=11, tile_size=256
    )


def test_512px_at_lower_zoom_matches_256px(pyramid) -> None:
    """The viewer's configuration must read the same level as the plain one."""
    from geoaicubes.api.tiles import tile_group_for

    for zoom in (12, 13, 14):
        plain = tile_group_for(str(pyramid), tile_z=zoom, tile_size=256)
        viewer = tile_group_for(str(pyramid), tile_z=zoom - 1, tile_size=512)
        assert plain == viewer, f"z{zoom} 256px vs z{zoom - 1} 512px diverged"
