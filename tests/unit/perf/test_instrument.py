"""Read counting and cache helpers. No ``data/`` and no network required."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr
from zarr.storage import LocalStore, MemoryStore

from geoaicubes.perf.instrument import (
    ReadTally,
    count_reads,
    current_rss_mb,
    drop_cache,
    peak_rss_mb,
    rss_delta,
)


@pytest.fixture
def sharded_store() -> MemoryStore:
    """Sharded v3 store: 32-px inner chunks inside 64-px shards."""
    data = np.arange(4 * 64 * 64, dtype="uint16").reshape(4, 64, 64)
    ds = xr.Dataset(
        {"data": (("time", "y", "x"), data)},
        coords={"time": np.arange(4), "y": np.arange(64.0), "x": np.arange(64.0)},
    )
    store = MemoryStore()
    ds.to_zarr(
        store,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (1, 32, 32), "shards": (1, 64, 64)}},
    )
    return store


def test_counts_gets_during_read(sharded_store: MemoryStore) -> None:
    ds = xr.open_zarr(sharded_store, consolidated=True, chunks=None)
    with count_reads() as tally:
        arr = ds.data.isel(time=0, y=slice(0, 8), x=slice(0, 8)).values
    assert arr.shape == (8, 8)
    assert tally.roundtrips > 0
    assert tally.wire_bytes > 0


def test_counts_index_fetches_separately(sharded_store: MemoryStore) -> None:
    """A sharded read must show index reads distinct from range reads."""
    ds = xr.open_zarr(sharded_store, consolidated=True, chunks=None)
    with count_reads() as tally:
        _ = ds.data.isel(time=0, y=slice(0, 8), x=slice(0, 8)).values
    assert tally.index_fetches >= 1
    assert tally.index_fetches <= tally.roundtrips


def test_tally_resets_between_blocks(sharded_store: MemoryStore) -> None:
    ds = xr.open_zarr(sharded_store, consolidated=True, chunks=None)
    with count_reads() as tally:
        _ = ds.data.isel(time=0, y=slice(0, 8), x=slice(0, 8)).values
        first = tally.roundtrips
        tally.reset()
        _ = ds.data.isel(time=1, y=slice(0, 8), x=slice(0, 8)).values
        second = tally.roundtrips
    assert first > 0
    assert second > 0


def test_originals_restored_after_block() -> None:
    before = LocalStore.get
    with count_reads():
        assert LocalStore.get is not before
    assert LocalStore.get is before


def test_originals_restored_after_exception() -> None:
    before = LocalStore.get
    before_partial = LocalStore.get_partial_values
    with pytest.raises(RuntimeError), count_reads():
        raise RuntimeError("boom")
    assert LocalStore.get is before
    assert LocalStore.get_partial_values is before_partial


def test_no_reads_outside_the_block(sharded_store: MemoryStore) -> None:
    ds = xr.open_zarr(sharded_store, consolidated=True, chunks=None)
    _ = ds.data.isel(time=0, y=slice(0, 4), x=slice(0, 4)).values
    with count_reads() as tally:
        pass
    assert tally.roundtrips == 0


def test_drop_cache_tolerates_missing_dir(tmp_path) -> None:
    assert drop_cache(tmp_path / "nope") == 0


def test_drop_cache_counts_files(tmp_path) -> None:
    (tmp_path / "a").write_bytes(b"x" * 16)
    (tmp_path / "b").write_bytes(b"y" * 16)
    assert drop_cache(tmp_path) == 2


def test_read_tally_amplification_math() -> None:
    tally = ReadTally(gets=2, wire_bytes=933_964)
    assert tally.roundtrips == 2
    assert round(933_964 / 65_536, 1) == 14.3


def test_peak_rss_mb_is_positive() -> None:
    assert peak_rss_mb() > 0


def test_current_rss_is_positive() -> None:
    assert current_rss_mb() > 0


def test_rss_delta_reports_a_delta() -> None:
    with rss_delta() as box:
        pass
    assert set(box) == {"before", "after", "delta"}
    assert box["delta"] >= 0.0


def test_rss_delta_closes_on_exception() -> None:
    with pytest.raises(RuntimeError):
        with rss_delta() as box:
            raise RuntimeError("boom")
    assert "delta" in box
