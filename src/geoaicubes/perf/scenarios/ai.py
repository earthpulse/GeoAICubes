"""AI data-path scenarios (A1/A2): feature extraction and chip loading.

Deliberately no optimiser steps. The question is not "how fast does the model
train" — it is "how fast can the storage feed it", which is the part the store
layout influences. Two families, because they read the data differently:

* **A1 Random Forest** consumes a long feature table: one row per labelled
  pixel-date, a handful of band values per row. Reads are scattered and tiny.
* **A2 U-Net** consumes batches of spatial chips: contiguous 256^2 blocks
  across several bands. Reads are large and rectangular.

The same frozen sample list is replayed against every backend, so a difference
in time is a difference in storage, not in sampling.

Spatial split
-------------
Samples are partitioned into spatially separated train/validation blocks by
grid cell, and each block is kept whole. Overlapping chips and repeated dates
of the same location therefore stay on one side of the split, which is what
prevents an accuracy figure from being inflated by leakage. The split is fixed
at manifest-build time, not chosen per run.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from geoaicubes.perf.instrument import Stopwatch, count_reads, drop_cache, peak_rss_mb
from geoaicubes.perf.manifest import S2_NIR, S2_RED
from geoaicubes.perf.readers import (
    READERS,
    ReaderSpec,
    StoreTarget,
    inner_chunk_map,
    is_remote,
    open_handle,
)
from geoaicubes.perf.rows import RunRow
from geoaicubes.perf.scenarios import StoreProfile

RowSink = Callable[[RunRow], None]

# Feature bands for the Random Forest. A small, fixed set so the row width is
# constant across backends: four optical bands including both NDVI inputs.
RF_BANDS: tuple[int, ...] = (0, 1, 2, S2_NIR)

# Chip geometry for the neural loader.
CHIP_SIZE = 256
CHIP_BANDS: tuple[int, ...] = (S2_RED, S2_NIR)


def _hash(payload: Any) -> str:
    arr = np.ascontiguousarray(payload)
    return hashlib.sha256(arr.tobytes()).hexdigest()[:16]


@dataclass(frozen=True)
class PixelSample:
    """One labelled pixel at one date — a Random Forest feature row."""

    y: int
    x: int
    time_pos: int


def build_pixel_samples(
    *,
    y0: int,
    x0: int,
    height: int,
    width: int,
    positions: tuple[int, ...],
    count: int,
    seed: int = 0,
    block: int = 64,
) -> tuple[PixelSample, ...]:
    """Scatter *count* pixel samples inside a window, spatially blocked.

    Sampling in blocks (rather than uniformly) mirrors how labelled pixels
    actually cluster inside parcels, and keeps the split honest.
    """
    rng = random.Random(seed)
    samples: list[PixelSample] = []
    while len(samples) < count:
        by = rng.randrange(0, max(1, height - block))
        bx = rng.randrange(0, max(1, width - block))
        for _ in range(min(8, count - len(samples))):
            y = y0 + by + rng.randrange(0, block)
            x = x0 + bx + rng.randrange(0, block)
            t = positions[rng.randrange(len(positions))] if positions else 0
            samples.append(PixelSample(y=y, x=x, time_pos=t))
    return tuple(samples[:count])


def split_spatial(
    samples: tuple[PixelSample, ...], *, block: int = 64, train_fraction: float = 0.75
) -> tuple[tuple[PixelSample, ...], tuple[PixelSample, ...]]:
    """Split by spatial block, never by individual pixel.

    A pixel-level split would put neighbouring, highly correlated samples on
    both sides and quietly inflate validation scores.

    ``block`` must be small relative to the sampling window. The demo windows
    are 256 px square, so a 512 px block yields a single block and an empty
    validation side; 64 px gives a useful number of held-out blocks.
    """
    keys: list[tuple[int, int]] = sorted(
        {(s.y // block, s.x // block) for s in samples}
    )
    if len(keys) < 2:
        return tuple(samples), ()
    cut = min(len(keys) - 1, max(1, round(len(keys) * train_fraction)))
    train_keys = set(keys[:cut])
    train = tuple(s for s in samples if (s.y // block, s.x // block) in train_keys)
    valid = tuple(s for s in samples if (s.y // block, s.x // block) not in train_keys)
    return train, valid


def run_a1(
    target: StoreTarget,
    profile: StoreProfile,
    reader: ReaderSpec,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    samples: tuple[PixelSample, ...],
    batch: int = 250,
    on_row: RowSink | None = None,
) -> list[RunRow]:
    """Extract Random Forest feature rows, two ways.

    ``point``    one read per sample — the naive remote pattern
    ``batched``  samples grouped by date, then read in contiguous slabs
    """
    rows: list[RunRow] = []
    if profile.band_dim is None or not samples:
        return rows
    if cache == "cold" and backend == "local" and not is_remote(target):
        drop_cache(target)

    band_dim = profile.band_dim
    time_dim = profile.time_dim or "time"

    # --- point-by-point ---
    handle = open_handle(target, reader)
    try:
        per_ms: list[float] = []
        rows_out: list[np.ndarray] = []
        with Stopwatch() as total, count_reads() as tally:
            for s in samples:
                with Stopwatch() as sw:
                    block = handle.fetch(
                        "data",
                        {
                            time_dim: s.time_pos,
                            band_dim: list(RF_BANDS),
                            "y": slice(s.y, s.y + 1),
                            "x": slice(s.x, s.x + 1),
                        },
                    )
                per_ms.append(sw.ms)
                rows_out.append(np.asarray(block).reshape(-1))
        feat = np.vstack(rows_out) if rows_out else np.zeros((0, len(RF_BANDS)))
        arr = np.asarray(per_ms)
        rows.append(
            RunRow(
                run_id=run_id,
                manifest_sha=manifest_sha,
                scenario="A1",
                case_id="point",
                store=profile.name,
                layout_id="baseline",
                reader_id=reader.id,
                backend=backend,
                cache=cache,
                workers=1,
                repeat=0,
                elapsed_ms=round(total.ms, 3),
                p50_ms=round(float(np.median(arr)), 3),
                p95_ms=round(float(np.percentile(arr, 95)), 3),
                useful_bytes=int(feat.nbytes),
                wire_bytes=tally.wire_bytes,
                roundtrips=tally.roundtrips,
                index_fetches=tally.index_fetches,
                range_fetches=tally.range_fetches,
                unit="row",
                units_per_s=round(len(samples) / (total.ms / 1000), 1)
                if total.ms > 0
                else 0.0,
                peak_rss_mb=peak_rss_mb(),
                result_hash=_hash(feat),
            )
        )
        if on_row is not None:
            on_row(rows[-1])
    finally:
        handle.close()

    # --- grouped by date, read in slabs ---
    # Row order is restored to the input order afterwards: otherwise the two
    # paths produce the same values in a different order and the result hashes
    # differ, which looks like a correctness failure.
    slot = {id(s): i for i, s in enumerate(samples)}
    ordered: list[np.ndarray | None] = [None] * len(samples)
    handle = open_handle(target, reader)
    try:
        by_date: dict[int, list[PixelSample]] = {}
        for s in samples:
            by_date.setdefault(s.time_pos, []).append(s)
        with Stopwatch() as total, count_reads() as tally:
            for t, group in by_date.items():
                group.sort(key=lambda s: (s.y, s.x))
                for start in range(0, len(group), batch):
                    chunk = group[start : start + batch]
                    ys = [s.y for s in chunk]
                    xs = [s.x for s in chunk]
                    y0, y1 = min(ys), max(ys) + 1
                    x0, x1 = min(xs), max(xs) + 1
                    slab = handle.fetch(
                        "data",
                        {
                            time_dim: t,
                            band_dim: list(RF_BANDS),
                            "y": slice(y0, y1),
                            "x": slice(x0, x1),
                        },
                    )
                    slab = np.asarray(slab)
                    if slab.ndim == 3:  # (bands, y, x)
                        picked = slab[:, [y - y0 for y in ys], [x - x0 for x in xs]].T
                    else:
                        picked = slab[[y - y0 for y in ys], [x - x0 for x in xs]][
                            :, None
                        ]
                    for sample, row in zip(chunk, np.asarray(picked), strict=True):
                        ordered[slot[id(sample)]] = row
        filled = [r if r is not None else np.zeros(len(RF_BANDS)) for r in ordered]
        feat_batched = np.vstack(filled) if filled else np.zeros((0, len(RF_BANDS)))
        rows.append(
            RunRow(
                run_id=run_id,
                manifest_sha=manifest_sha,
                scenario="A1",
                case_id="batched",
                store=profile.name,
                layout_id="baseline",
                reader_id=reader.id,
                backend=backend,
                cache=cache,
                workers=1,
                repeat=0,
                elapsed_ms=round(total.ms, 3),
                useful_bytes=int(feat_batched.nbytes),
                wire_bytes=tally.wire_bytes,
                roundtrips=tally.roundtrips,
                index_fetches=tally.index_fetches,
                range_fetches=tally.range_fetches,
                unit="row",
                units_per_s=(
                    round(len(samples) / (total.ms / 1000), 1) if total.ms > 0 else 0.0
                ),
                peak_rss_mb=peak_rss_mb(),
                result_hash=_hash(feat_batched),
            )
        )
        if on_row is not None:
            on_row(rows[-1])
    finally:
        handle.close()
    return rows


def build_chip_list(
    *,
    y0: int,
    x0: int,
    height: int,
    width: int,
    positions: tuple[int, ...],
    count: int,
    size: int = CHIP_SIZE,
    seed: int = 0,
) -> tuple[tuple[int, int, int], ...]:
    """Fixed chip manifest: (time_pos, y, x) tuples, seeded and reproducible."""
    rng = random.Random(seed)
    out: list[tuple[int, int, int]] = []
    for _ in range(count):
        y = y0 + rng.randrange(0, max(1, height - size))
        x = x0 + rng.randrange(0, max(1, width - size))
        t = positions[rng.randrange(len(positions))] if positions else 0
        out.append((t, y, x))
    return tuple(out)


def run_a2(
    target: StoreTarget,
    profile: StoreProfile,
    reader: ReaderSpec,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    chips: tuple[tuple[int, int, int], ...],
    size: int = CHIP_SIZE,
    concurrency: tuple[int, ...] = (1, 4),
    on_row: RowSink | None = None,
) -> list[RunRow]:
    """Replay a fixed chip list — the neural loader's steady state.

    One row per worker count. ``units_per_s`` is chips/s, which converts
    directly into batch wait time during an epoch.
    """
    from concurrent.futures import ThreadPoolExecutor

    rows: list[RunRow] = []
    if profile.band_dim is None or not chips:
        return rows
    band_dim = profile.band_dim
    time_dim = profile.time_dim or "time"

    for workers in concurrency:
        if cache == "cold" and backend == "local" and not is_remote(target):
            drop_cache(target)
        handle = open_handle(target, reader)
        try:
            sizes: list[int] = []

            def one(
                chip: tuple[int, int, int],
                _handle: Any = handle,
                _sizes: list[int] = sizes,
            ) -> float:
                t, y, x = chip
                timer = Stopwatch()
                with timer:
                    block = _handle.fetch(
                        "data",
                        {
                            time_dim: t,
                            band_dim: list(CHIP_BANDS),
                            "y": slice(y, y + size),
                            "x": slice(x, x + size),
                        },
                    )
                _sizes.append(int(np.asarray(block).nbytes))
                return timer.ms

            with count_reads() as tally:
                if workers == 1:
                    per = [one(c) for c in chips]
                else:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        per = list(pool.map(one, chips))
            arr = np.asarray(per)
            first = float(arr[0]) if arr.size else 0.0
            steady = float(np.median(arr[1:])) if arr.size > 1 else first
            total = float(arr.sum()) if workers == 1 else float(arr.max())
            rows.append(
                RunRow(
                    run_id=run_id,
                    manifest_sha=manifest_sha,
                    scenario="A2",
                    case_id=f"chips_w{workers}",
                    store=profile.name,
                    layout_id="baseline",
                    reader_id=reader.id,
                    backend=backend,
                    cache=cache,
                    workers=workers,
                    repeat=0,
                    elapsed_ms=round(total, 3),
                    p50_ms=round(steady, 3),
                    p95_ms=round(float(np.percentile(arr, 95)), 3),
                    useful_bytes=int(sum(sizes)),
                    wire_bytes=tally.wire_bytes,
                    roundtrips=tally.roundtrips,
                    index_fetches=tally.index_fetches,
                    range_fetches=tally.range_fetches,
                    payload_bytes=int(sum(sizes) // max(len(sizes), 1)),
                    unit="chip",
                    units_per_s=round(len(chips) / (total / 1000), 2)
                    if total > 0
                    else 0.0,
                    peak_rss_mb=peak_rss_mb(),
                    error=f"first_chip_ms={first:.1f}",
                )
            )
            if on_row is not None:
                on_row(rows[-1])
        finally:
            handle.close()
    return rows


def default_readers() -> tuple[ReaderSpec, ...]:
    return (READERS["numpy"], READERS["dask-native"])


def chunk_summary(target: StoreTarget) -> dict[str, int]:
    """Inner chunk shape, useful for interpreting chip efficiency."""
    try:
        return inner_chunk_map(target)
    except Exception:
        return {}
