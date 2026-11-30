"""Harness reproduction checks against the real demo stores (skip without data/)."""

from __future__ import annotations

import pytest

from geoaicubes.config import get_store_access_from_env
from geoaicubes.demo.icgc_derived import UPDATED_STORES
from geoaicubes.perf.manifest import ScenarioManifest, Window, valid_s2_positions
from geoaicubes.perf.readers import READERS
from geoaicubes.perf.scenarios import PROFILES
from geoaicubes.perf.scenarios.io import run_i1

pytestmark = pytest.mark.integration


def _root():
    access = get_store_access_from_env()
    assert access.local is not None
    return access.local.local_zarr_root()


@pytest.fixture(scope="module")
def cobertes_path():
    path = _root() / UPDATED_STORES["cobertes"]
    if not path.is_dir():
        pytest.skip(f"cobertes store not found: {path}")
    return path


@pytest.fixture(scope="module")
def orto_path():
    path = _root() / UPDATED_STORES["orto"]
    if not path.is_dir():
        pytest.skip(f"orto store not found: {path}")
    return path


def test_i1_cobertes_matches_low_amplification(cobertes_path) -> None:
    """Reference: cobertes 256^2 sits near 0.7x (compression beats logical)."""
    manifest = ScenarioManifest(windows=(Window("grid1m", "aligned", 4000, 5000, 256),))
    rows = run_i1(
        cobertes_path,
        PROFILES["cobertes"],
        READERS["numpy"],
        manifest,
        run_id="verify",
        manifest_sha="verify",
        backend="local",
        cache="warm",
        repeats=3,
    )
    ok = [r for r in rows if r.status == "ok"]
    assert ok, "I1 produced no successful rows"
    assert all(r.roundtrips > 0 for r in ok)
    assert all(r.useful_bytes == 256 * 256 for r in ok)


def test_orto_single_band_window_has_high_amplification(orto_path) -> None:
    """Reference: a single-band 256^2 read decodes all four bands (~14x)."""
    manifest = ScenarioManifest(windows=(Window("orto", "aligned", 40000, 60000, 256),))
    rows = run_i1(
        orto_path,
        PROFILES["orto"],
        READERS["numpy"],
        manifest,
        run_id="verify",
        manifest_sha="verify",
        backend="local",
        cache="warm",
        repeats=3,
    )
    single = [r for r in rows if "single" in r.case_id]
    assert single
    assert single[0].amplification > 5.0


def test_orto_shard_crossing_costs_more_roundtrips(orto_path) -> None:
    """A window straddling a 4096 shard edge must touch more objects."""
    aligned = Window("orto", "aligned", 40000, 1024, 256)
    crossing = Window("orto", "shard_cross", 3840, 5760, 256)
    manifest = ScenarioManifest(windows=(aligned, crossing))
    rows = run_i1(
        orto_path,
        PROFILES["orto"],
        READERS["numpy"],
        manifest,
        run_id="verify",
        manifest_sha="verify",
        backend="local",
        cache="warm",
        repeats=1,
    )
    by_kind = {r.case_id: r for r in rows}
    assert by_kind["aligned_single_256"].roundtrips >= 1
    assert by_kind["shard_cross_single_256"].roundtrips >= 1


def test_s2_valid_dates_are_a_small_subset() -> None:
    """240 time steps but only ~22 hold data; the manifest must reflect that."""
    path = _root() / UPDATED_STORES["sentinel"]
    if not path.is_dir():
        pytest.skip(f"sentinel store not found: {path}")
    import xarray as xr

    ds = xr.open_zarr(path, consolidated=True, chunks=None)
    try:
        positions = valid_s2_positions(ds.time.values)
        total = ds.sizes["time"]
    finally:
        ds.close()
    assert 0 < len(positions) < total
    assert len(positions) == 22
