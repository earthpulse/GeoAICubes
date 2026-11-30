"""I0, I1, I2, I3 — the local/cloud I/O and processing scenarios."""

from __future__ import annotations

import hashlib
import random
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from geoaicubes.perf.instrument import (
    Stopwatch,
    count_reads,
    drop_cache,
    peak_rss_mb,
    rss_delta,
)
from geoaicubes.perf.manifest import S2_NIR, S2_RED, ScenarioManifest
from geoaicubes.perf.progress import log_row
from geoaicubes.perf.readers import ReaderSpec, open_handle
from geoaicubes.perf.rows import RunRow
from geoaicubes.perf.scenarios import PROFILES, StoreProfile, i1_indexers, i1_modes


def _hash(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()[:16]


# Called with each finished row so numbers stream while the run proceeds.
RowSink = Callable[[RunRow], None]


def _default_sink(row: RunRow) -> None:
    log_row(row)


def _case_row(
    *,
    run_id: str,
    manifest_sha: str,
    scenario: str,
    case_id: str,
    store: str,
    reader: ReaderSpec,
    backend: str,
    cache: str,
    workers: int = 1,
    repeat: int = 0,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "manifest_sha": manifest_sha,
        "scenario": scenario,
        "case_id": case_id,
        "store": store,
        "layout_id": "baseline",
        "reader_id": reader.id,
        "backend": backend,
        "cache": cache,
        "workers": workers,
        "repeat": repeat,
    }


def _prepare_cache(path: Path, cache: str, backend: str) -> str:
    """Drop page cache for local cold runs; report the achieved state."""
    if cache == "cold" and backend == "local":
        drop_cache(path)
        return "cold(fadvise)"
    return cache


def run_i0(
    path: Path,
    profile: StoreProfile,
    reader: ReaderSpec,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    repeats: int,
    on_row: RowSink = _default_sink,
) -> list[RunRow]:
    """Open the store, then force one valid pixel: metadata + first-data cost."""
    rows: list[RunRow] = []
    indexers: dict[str, Any] = {"y": 0, "x": 0}
    if profile.has_time and profile.time_dim is not None:
        indexers[profile.time_dim] = 0
    if profile.band_dim is not None:
        indexers[profile.band_dim] = profile.single_band
    for i in range(repeats):
        state = _prepare_cache(path, cache, backend)
        # One span covers open + first pixel: that is what I0 measures.
        with rss_delta() as rss, Stopwatch() as open_sw, count_reads() as open_tally:
            handle = open_handle(path, reader)
            with Stopwatch() as first_sw, count_reads() as first_tally:
                arr = handle.fetch("data", indexers)
            handle.close()
        rows.append(
            RunRow(
                **_case_row(
                    run_id=run_id,
                    manifest_sha=manifest_sha,
                    scenario="I0",
                    case_id="open+first_pixel",
                    store=profile.name,
                    reader=reader,
                    backend=backend,
                    cache=state,
                    repeat=i,
                ),
                elapsed_ms=round(open_sw.ms + first_sw.ms, 3),
                useful_bytes=int(arr.nbytes),
                wire_bytes=open_tally.wire_bytes + first_tally.wire_bytes,
                roundtrips=open_tally.roundtrips + first_tally.roundtrips,
                index_fetches=open_tally.index_fetches + first_tally.index_fetches,
                range_fetches=open_tally.range_fetches + first_tally.range_fetches,
                peak_rss_mb=peak_rss_mb(),
                peak_rss_delta_mb=rss["delta"],
                result_hash=_hash(arr),
            )
        )
        on_row(rows[-1])
    return rows


def run_i1(
    path: Path,
    profile: StoreProfile,
    reader: ReaderSpec,
    manifest: ScenarioManifest,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    repeats: int,
    sizes: tuple[int, ...] | None = None,
    on_row: RowSink = _default_sink,
) -> list[RunRow]:
    """Spatial windows: aligned / chunk-crossing / shard-crossing / edge."""
    rows: list[RunRow] = []
    handle = open_handle(path, reader)
    try:
        for window in (w for w in manifest.windows if w.grid == profile.grid):
            if sizes is not None and window.size not in sizes:
                continue
            for mode in i1_modes(profile):
                indexers = i1_indexers(profile, window, mode)
                case = f"{window.kind}_{mode}_{window.size}"
                for i in range(repeats):
                    state = _prepare_cache(path, cache, backend)
                    with (
                        rss_delta() as rss,
                        Stopwatch() as sw,
                        count_reads() as tally,
                    ):
                        arr = handle.fetch("data", indexers)
                    rows.append(
                        RunRow(
                            **_case_row(
                                run_id=run_id,
                                manifest_sha=manifest_sha,
                                scenario="I1",
                                case_id=case,
                                store=profile.name,
                                reader=reader,
                                backend=backend,
                                cache=state,
                                repeat=i,
                            ),
                            elapsed_ms=round(sw.ms, 3),
                            useful_bytes=int(arr.nbytes),
                            wire_bytes=tally.wire_bytes,
                            roundtrips=tally.roundtrips,
                            index_fetches=tally.index_fetches,
                            range_fetches=tally.range_fetches,
                            peak_rss_mb=peak_rss_mb(),
                            peak_rss_delta_mb=rss["delta"],
                            result_hash=_hash(arr),
                        )
                    )
                    on_row(rows[-1])
    finally:
        handle.close()
    return rows


def run_i2(
    path: Path,
    profile: StoreProfile,
    reader: ReaderSpec,
    manifest: ScenarioManifest,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    worker_counts: tuple[int, ...],
    seed: int = 0,
    limit: int = 32,
    window_size: int = 256,
    on_row: RowSink = _default_sink,
) -> list[RunRow]:
    """Block-order vs seeded-random scan at 1 and N workers."""
    rows: list[RunRow] = []
    picks = [
        (w.y0, w.x0)
        for w in manifest.windows
        if w.grid == profile.grid and w.kind == "aligned" and w.size == window_size
    ][:limit]
    if not picks:
        return rows
    shuffled = picks[:]
    random.Random(seed).shuffle(shuffled)

    handle = open_handle(path, reader)
    try:
        for order_name, order in (("block", picks), ("random", shuffled)):
            for workers in worker_counts:
                state = _prepare_cache(path, cache, backend)

                base: dict[str, Any] = {}
                if profile.has_time and profile.time_dim is not None:
                    base[profile.time_dim] = 0
                if profile.band_dim is not None:
                    base[profile.band_dim] = profile.single_band

                def one(
                    pos: tuple[int, int], _base: dict[str, Any] = base
                ) -> np.ndarray:
                    return handle.fetch(
                        "data",
                        {
                            **_base,
                            "y": slice(pos[0], pos[0] + window_size),
                            "x": slice(pos[1], pos[1] + window_size),
                        },
                    )

                with Stopwatch() as sw, count_reads() as tally:
                    if workers == 1:
                        results = [one(pos) for pos in order]
                    else:
                        with ThreadPoolExecutor(max_workers=workers) as pool:
                            results = list(pool.map(one, order))
                useful = sum(int(r.nbytes) for r in results)
                rows.append(
                    RunRow(
                        **_case_row(
                            run_id=run_id,
                            manifest_sha=manifest_sha,
                            scenario="I2",
                            case_id=f"{order_name}_w{workers}",
                            store=profile.name,
                            reader=reader,
                            backend=backend,
                            cache=state,
                            workers=workers,
                        ),
                        elapsed_ms=round(sw.ms, 3),
                        useful_bytes=useful,
                        wire_bytes=tally.wire_bytes,
                        roundtrips=tally.roundtrips,
                        index_fetches=tally.index_fetches,
                        range_fetches=tally.range_fetches,
                        peak_rss_mb=peak_rss_mb(),
                    )
                )
                on_row(rows[-1])
    finally:
        handle.close()
    return rows


def _ndvi(red: np.ndarray, nir: np.ndarray) -> np.ndarray:
    """Per-pixel NDVI with nodata and zero-denominator masking."""
    red = red.astype("float32")
    nir = nir.astype("float32")
    denom = nir + red
    out = np.full(denom.shape, np.nan, dtype="float32")
    np.divide(nir - red, denom, out=out, where=denom > 0)
    return out


def run_i3(
    path: Path,
    profile: StoreProfile,
    reader: ReaderSpec,
    manifest: ScenarioManifest,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    repeats: int,
    depths: tuple[int, ...] | None = None,
    on_row: RowSink = _default_sink,
) -> list[RunRow]:
    """Field NDVI across a range of date depths, plus per-date mean and valid count.

    Field bounds are resolved on the store's own grid, so the same ROI is
    measured at 1 m on the label grid and at 10 m on Sentinel. Skipped for
    stores without a band dimension.
    """
    rows: list[RunRow] = []
    if profile.band_dim is None:
        return rows
    positions = manifest.series_positions
    if not positions:
        return rows
    band_dim = profile.band_dim
    dates_depth = depths or (1, 4, len(positions))
    depths = sorted({d for d in dates_depth if 0 < d <= len(positions)})
    for field in manifest.fields_for_grid(profile.grid):
        for n_dates in depths:
            chosen = list(positions[:n_dates])
            case = f"{field.name}_n{n_dates}"
            for i in range(repeats):
                state = _prepare_cache(path, cache, backend)
                handle = open_handle(path, reader)
                try:
                    indexers: dict[str, Any] = dict(field.indexers)
                    indexers["time"] = chosen
                    with (
                        rss_delta() as rss,
                        Stopwatch() as sw,
                        count_reads() as tally,
                    ):
                        red = handle.fetch("data", {**indexers, band_dim: S2_RED})
                        nir = handle.fetch("data", {**indexers, band_dim: S2_NIR})
                        ndvi = _ndvi(red, nir)
                        per_date_mean = np.nanmean(ndvi, axis=(1, 2))
                        valid = np.sum(np.isfinite(ndvi), axis=(1, 2)).astype("float32")
                finally:
                    handle.close()
                assert n_dates == 1 or red.shape[0] == n_dates
                if red.shape[0] < n_dates:
                    continue
                payload = np.concatenate(
                    [np.atleast_1d(per_date_mean), np.atleast_1d(valid)]
                )
                rows.append(
                    RunRow(
                        **_case_row(
                            run_id=run_id,
                            manifest_sha=manifest_sha,
                            scenario="I3",
                            case_id=case,
                            store=profile.name,
                            reader=reader,
                            backend=backend,
                            cache=state,
                            repeat=i,
                        ),
                        elapsed_ms=round(sw.ms, 3),
                        useful_bytes=int(red.nbytes + nir.nbytes),
                        wire_bytes=tally.wire_bytes,
                        roundtrips=tally.roundtrips,
                        index_fetches=tally.index_fetches,
                        range_fetches=tally.range_fetches,
                        peak_rss_mb=peak_rss_mb(),
                        peak_rss_delta_mb=rss["delta"],
                        unit="date",
                        units_per_s=(
                            round(n_dates / (sw.ms / 1000), 2) if sw.ms > 0 else 0.0
                        ),
                        result_hash=_hash(payload),
                    )
                )
                on_row(rows[-1])
    return rows


def resolve_profile(store: str) -> StoreProfile:
    """Look up a store profile by short name."""
    if store not in PROFILES:
        raise ValueError(f"Unknown store {store!r}; expected one of {sorted(PROFILES)}")
    return PROFILES[store]
