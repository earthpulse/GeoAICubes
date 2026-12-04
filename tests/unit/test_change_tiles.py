"""Change-tile level pairing and background detection (D2.1 / D2.2)."""

from __future__ import annotations

from geoaicubes.api.change_tiles import shared_change_groups
from geoaicubes.io.levels import Level


def _store(monkeypatch, target: str, levels: list[Level]) -> str:
    """Register *levels* as the store's ladder without touching the filesystem."""
    import geoaicubes.api.change_tiles as module

    original = module.store_levels

    def fake(store: str):
        if store == target:
            return levels
        return original(store)

    monkeypatch.setattr(module, "store_levels", fake)
    return target


# Two ladders with the same factor names but different ground resolutions - which is
# exactly the cobertes (L0 1 m) vs orto (L0 0.25 m) case.
_COBERTES = [
    Level("L0", None, 1.0, 1),
    Level("L8", "overviews/L8", 8.0, 8),
    Level("L64", "overviews/L64", 64.0, 64),
]
_ORTO = [
    Level("L0", None, 0.25, 1),
    Level("L8", "overviews/L8", 2.0, 8),
    Level("L64", "overviews/L64", 16.0, 64),
]


def test_same_ladder_pairs_equal_levels(monkeypatch) -> None:
    """RF vs UNet is the same grid, so the chosen levels must be identical."""
    a = _store(monkeypatch, "/a.zarr", _COBERTES)
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    for zoom in (10, 12, 14, 16):
        group_a, group_b, note = shared_change_groups(a, b, zoom=zoom, tile_size=512)
        assert group_a == group_b
        assert note == ""


def test_different_ladders_pair_by_resolution_not_by_name(monkeypatch) -> None:
    """``L8`` is 8 m in one store and 2 m in the other, so names must not be matched."""
    a = _store(monkeypatch, "/cob.zarr", _COBERTES)
    b = _store(monkeypatch, "/orto.zarr", _ORTO)
    group_a, group_b, note = shared_change_groups(a, b, zoom=11, tile_size=512)
    # 8 m vs 16 m is the closest pair the two ladders can offer at this zoom.
    assert (group_a, group_b) == ("overviews/L8", "overviews/L64")
    assert "8 m vs 16 m" in note


def test_note_is_empty_when_the_pair_is_exact(monkeypatch) -> None:
    a = _store(monkeypatch, "/a.zarr", _COBERTES)
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    _group_a, _group_b, note = shared_change_groups(a, b, zoom=12, tile_size=512)
    assert note == ""


def test_coarser_pair_wins_on_an_equal_ratio(monkeypatch) -> None:
    """1:1 and 8:8 are equally close; taking the fine one reads 64x the pixels."""
    a = _store(monkeypatch, "/a.zarr", _COBERTES)
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    group_a, group_b, _note = shared_change_groups(a, b, zoom=10, tile_size=512)
    assert (group_a, group_b) == ("overviews/L64", "overviews/L64")


def test_explicit_groups_are_never_overridden(monkeypatch) -> None:
    a = _store(monkeypatch, "/a.zarr", _COBERTES)
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    assert shared_change_groups(
        a, b, zoom=12, tile_size=512, explicit_a="overviews/L64"
    )[:2] == ("overviews/L64", None)


def test_store_without_pyramid_falls_back_to_base(monkeypatch) -> None:
    """A store with only L0 still pairs with the other base when resolutions match."""
    a = _store(monkeypatch, "/flat.zarr", [Level("L0", None, 1.0, 1)])
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    group_a, group_b, note = shared_change_groups(a, b, zoom=12, tile_size=512)
    assert group_a is None
    assert group_b is None  # cobertes L0 is also 1 m, so the pair is exact
    assert note == ""


def test_unmatchable_ladder_reports_the_residual_mismatch(monkeypatch) -> None:
    """2.5 m cannot meet 1 m or 8 m; the note must say so instead of staying quiet."""
    a = _store(monkeypatch, "/coarse.zarr", [Level("L0", None, 2.5, 1)])
    b = _store(monkeypatch, "/b.zarr", _COBERTES)
    group_a, group_b, note = shared_change_groups(a, b, zoom=12, tile_size=512)
    assert (group_a, group_b) == (None, None)
    assert "2.5 m vs 1 m" in note
    assert "may read as change" in note


def test_both_flat_stores_use_the_base_array(monkeypatch) -> None:
    a = _store(monkeypatch, "/a.zarr", [Level("L0", None, 1.0, 1)])
    b = _store(monkeypatch, "/b.zarr", [Level("L0", None, 1.0, 1)])
    assert shared_change_groups(a, b, zoom=12, tile_size=512) == (None, None, "")


# --- background detection ----------------------------------------------------------


def test_background_values_reads_the_class_table() -> None:
    import numpy as np
    import xarray as xr

    from geoaicubes.io.render import background_values

    da = xr.DataArray(
        np.zeros((2, 2), dtype=np.uint8),
        dims=("y", "x"),
        attrs={
            "geoaicubes_class_table": '{"0": "No data / background", "1": "Conreus"}',
        },
    )
    assert background_values(da) == [0.0]


def test_background_values_prefers_fill_value() -> None:
    import numpy as np
    import xarray as xr

    from geoaicubes.io.render import background_values

    da = xr.DataArray(
        np.zeros((2, 2), dtype=np.float32),
        dims=("y", "x"),
        attrs={"_FillValue": -9999.0},
    )
    assert background_values(da) == [-9999.0]


def test_background_values_is_empty_without_metadata() -> None:
    """No claim is better than a wrong one: nothing marked means every pixel counts."""
    import numpy as np
    import xarray as xr

    from geoaicubes.io.render import background_values

    da = xr.DataArray(
        np.zeros((2, 2), dtype=np.float32),
        dims=("y", "x"),
        attrs={"units": "m"},
    )
    assert background_values(da) == []


def test_background_values_deduplicates() -> None:
    import numpy as np
    import xarray as xr

    from geoaicubes.io.render import background_values

    da = xr.DataArray(
        np.zeros((2, 2), dtype=np.uint8),
        dims=("y", "x"),
        attrs={
            "nodata": 0,
            "geoaicubes_class_table": '{"0": "background", "1": "Conreus"}',
        },
    )
    assert background_values(da) == [0.0]
