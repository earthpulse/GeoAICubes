"""Aggregate latency, throughput and read amplification across repeated measurements."""

from __future__ import annotations

import numpy as np

from geoaicubes.perf.rows import RunRow


def summarise(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "median": round(float(np.median(arr)), 3),
        "min": round(float(arr.min()), 3),
        "max": round(float(arr.max()), 3),
        "p95": round(float(np.percentile(arr, 95)), 3),
        "iqr": round(float(np.percentile(arr, 75) - np.percentile(arr, 25)), 3),
    }


def latency_floor_ms(roundtrips: int, rtt_ms: float | None) -> float | None:
    """Arithmetic floor from round-trips x RTT. Not a measurement.

    A layout needing 44 round-trips cannot serve that read in under
    44 x RTT on a given endpoint, whatever the byte count is.
    """
    if rtt_ms is None or roundtrips <= 0:
        return None
    return round(roundtrips * rtt_ms, 1)


def useful_mib_s(useful_bytes: float, elapsed_ms: float) -> float:
    """Logical MiB/s — native cells x bands x dtype before compression."""
    if elapsed_ms <= 0:
        return 0.0
    return round((useful_bytes / 2**20) / (elapsed_ms / 1000), 3)


def group_key(row: RunRow) -> tuple[str, str, str, str, str, int]:
    return (row.scenario, row.store, row.reader_id, row.cache, row.backend, row.workers)


def paired_delta(baseline_ms: float, candidate_ms: float) -> float:
    """Fractional improvement; positive means the candidate is faster."""
    if baseline_ms <= 0:
        return 0.0
    return round(1.0 - (candidate_ms / baseline_ms), 4)


def break_even_uses(
    build_ms: float, baseline_ms: float, candidate_ms: float
) -> float | None:
    """Uses needed to repay build cost. None when the candidate is not cheaper."""
    saving = baseline_ms - candidate_ms
    if saving <= 0:
        return None
    return round(build_ms / saving, 1)
