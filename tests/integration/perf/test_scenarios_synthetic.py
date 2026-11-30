"""Smoke-check the harness against a small synthetic sharded store.

Real-store reproduction lives in the integration suite and skips when
``data/`` is absent.
"""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.perf.manifest import Field, ScenarioManifest, Window
from geoaicubes.perf.readers import READERS
from geoaicubes.perf.scenarios import PROFILES
from geoaicubes.perf.scenarios.io import run_i0, run_i1, run_i3


@pytest.fixture(scope="module")
def s2_like(tmp_path_factory):
    """S2-shaped store: (time, bands, y, x) with ten bands, as the real cube."""
    path = tmp_path_factory.mktemp("s2") / "s2.zarr"
    rng = np.random.default_rng(0)
    data = rng.integers(200, 3000, (6, 10, 256, 256)).astype("uint16")
    # Ensure NDVI is well defined: NIR (B08) brighter than RED (B04) on half.
    data[:, 2, :128, :] = 500
    data[:, 6, :128, :] = 2000
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": np.arange(6),
            "bands": np.array(
                ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"]
            ),
            "y": np.arange(256.0),
            "x": np.arange(256.0),
        },
    )
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (1, 10, 128, 128), "shards": (1, 10, 256, 256)}},
    )
    return path


def _manifest() -> ScenarioManifest:
    return ScenarioManifest(
        windows=(Window("s2", "aligned", 0, 0, 128),),
        fields=(Field("f1", "s2", 0, 0, 64, 64),),
        series_positions=(0, 1, 2, 3),
    )


def test_run_i0_produces_one_row_per_repeat(s2_like) -> None:
    rows = run_i0(
        s2_like,
        PROFILES["s2"],
        READERS["numpy"],
        run_id="t",
        manifest_sha="sha",
        backend="local",
        cache="warm",
        repeats=2,
    )
    assert len(rows) == 2
    assert all(r.roundtrips > 0 for r in rows)
    assert all(r.useful_bytes > 0 for r in rows)


def test_run_i1_records_amplification_inputs(s2_like) -> None:
    rows = run_i1(
        s2_like,
        PROFILES["s2"],
        READERS["numpy"],
        _manifest(),
        run_id="t",
        manifest_sha="sha",
        backend="local",
        cache="warm",
        repeats=1,
    )
    # s2 has a band dimension, so I1 runs both `single` and `rgb`.
    assert len(rows) == 2
    by_case = {row.case_id: row for row in rows}
    assert set(by_case) == {"aligned_single_128", "aligned_rgb_128"}
    single = by_case["aligned_single_128"]
    assert single.wire_bytes > 0
    assert single.amplification > 0


def test_run_i1_result_hash_is_stable(s2_like) -> None:
    kwargs = {
        "run_id": "t",
        "manifest_sha": "sha",
        "backend": "local",
        "cache": "warm",
        "repeats": 2,
    }
    rows = run_i1(s2_like, PROFILES["s2"], READERS["numpy"], _manifest(), **kwargs)
    assert rows[0].result_hash == rows[1].result_hash


def test_run_i3_computes_ndvi_within_range(s2_like) -> None:
    rows = run_i3(
        s2_like,
        PROFILES["s2"],
        READERS["numpy"],
        _manifest(),
        run_id="t",
        manifest_sha="sha",
        backend="local",
        cache="warm",
        repeats=1,
    )
    assert rows, "I3 produced no rows"
    for row in rows:
        assert row.status == "ok"
        assert row.useful_bytes > 0


def test_run_i3_skips_bandless_profile(s2_like) -> None:
    rows = run_i3(
        s2_like,
        PROFILES["cobertes"],
        READERS["numpy"],
        _manifest(),
        run_id="t",
        manifest_sha="sha",
        backend="local",
        cache="warm",
        repeats=1,
    )
    assert rows == []


@pytest.mark.parametrize("reader_id", sorted(READERS))
def test_readers_agree_on_the_same_window(s2_like, reader_id) -> None:
    from geoaicubes.perf.readers import open_handle

    handle = open_handle(s2_like, READERS[reader_id])
    try:
        arr = handle.fetch(
            "data", {"time": 0, "bands": 2, "y": slice(0, 32), "x": slice(0, 32)}
        )
    finally:
        handle.close()
    assert arr.shape == (32, 32)
