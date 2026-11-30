"""Store profiles and indexer construction across heterogeneous dims."""

from __future__ import annotations

import pytest

from geoaicubes.perf.manifest import Window
from geoaicubes.perf.scenarios import PROFILES, i1_indexers, i1_modes


def test_every_profile_has_a_grid_and_store_key() -> None:
    assert set(PROFILES) == {"orto", "s2", "ndsm", "cobertes"}
    for profile in PROFILES.values():
        assert profile.grid in {"orto", "grid1m", "s2"}
        assert profile.store_key


def test_bandless_stores_expose_no_rgb() -> None:
    assert PROFILES["ndsm"].band_dim is None
    assert PROFILES["cobertes"].band_dim is None
    assert i1_modes(PROFILES["ndsm"]) == ("single",)
    assert i1_modes(PROFILES["cobertes"]) == ("single",)


def test_banded_stores_expose_rgb() -> None:
    assert i1_modes(PROFILES["orto"]) == ("single", "rgb")
    assert i1_modes(PROFILES["s2"]) == ("single", "rgb")


def test_s2_single_band_uses_red() -> None:
    indexers = i1_indexers(PROFILES["s2"], Window("s2", "aligned", 0, 0, 256), "single")
    assert indexers["bands"] == 2


def test_time_is_always_pinned_for_temporal_stores() -> None:
    """Without this a "single window" silently returns all 240 dates."""
    for name in ("orto", "s2", "ndsm"):
        indexers = i1_indexers(
            PROFILES[name], Window("x", "aligned", 0, 0, 256), "single"
        )
        assert indexers["time"] == 0


def test_timeless_stores_get_no_time_indexer() -> None:
    indexers = i1_indexers(
        PROFILES["cobertes"], Window("grid1m", "aligned", 0, 0, 256), "single"
    )
    assert "time" not in indexers


def test_time_index_is_configurable() -> None:
    indexers = i1_indexers(
        PROFILES["s2"], Window("s2", "aligned", 0, 0, 256), "single", time_index=21
    )
    assert indexers["time"] == 21


def test_bandless_indexers_never_add_a_band_key() -> None:
    indexers = i1_indexers(
        PROFILES["ndsm"], Window("grid1m", "aligned", 0, 0, 256), "single"
    )
    assert "bands" not in indexers
    assert "band" not in indexers


def test_rgb_indexers_select_three_bands() -> None:
    indexers = i1_indexers(
        PROFILES["orto"], Window("orto", "aligned", 0, 0, 256), "rgb"
    )
    band_slice = indexers["bands"]
    assert isinstance(band_slice, slice)
    assert band_slice.stop == 3


def test_spatial_indexers_are_slices_of_the_right_size() -> None:
    window = Window("orto", "aligned", 100, 200, 1024)
    indexers = i1_indexers(PROFILES["orto"], window, "single")
    assert indexers["y"] == slice(100, 1124)
    assert indexers["x"] == slice(200, 1224)


def test_single_mode_pins_every_non_spatial_dim() -> None:
    """A "single window" must be one date and one band, never a stack."""
    for name in ("orto", "s2"):
        indexers = i1_indexers(
            PROFILES[name], Window("x", "aligned", 0, 0, 256), "single"
        )
        non_spatial = {k: v for k, v in indexers.items() if k not in ("y", "x")}
        assert non_spatial, f"{name} leaves a non-spatial dim unselected"
        for dim, value in non_spatial.items():
            assert not isinstance(value, slice) or (value.stop - value.start) == 1, (
                f"{name}.{dim} still selects a range: {value!r}"
            )


def test_unknown_mode_raises() -> None:
    with pytest.raises(ValueError, match="Unknown I1 mode"):
        i1_indexers(PROFILES["orto"], Window("orto", "aligned", 0, 0, 256), "rgba")
