"""Formulas that carry the D1.3 argument."""

from __future__ import annotations

import pytest

from geoaicubes.perf.stats import (
    break_even_uses,
    latency_floor_ms,
    paired_delta,
    summarise,
    useful_mib_s,
)


def test_latency_floor_matches_measured_s2_series() -> None:
    """44 round-trips at the measured 28.6 ms RTT to gra."""
    assert latency_floor_ms(44, 28.6) == pytest.approx(1258.4, abs=0.1)


def test_latency_floor_none_without_rtt() -> None:
    assert latency_floor_ms(44, None) is None
    assert latency_floor_ms(0, 28.6) is None
    assert latency_floor_ms(-3, 28.6) is None


def test_summarise_reports_n_and_p95() -> None:
    stats = summarise([1.0, 2.0, 3.0, 4.0, 100.0])
    assert stats is not None
    assert stats["n"] == 5
    assert stats["median"] == 3.0
    assert stats["min"] == 1.0
    assert stats["max"] == 100.0
    assert stats["p95"] > stats["median"]


def test_summarise_single_sample() -> None:
    stats = summarise([7.5])
    assert stats is not None
    assert stats["median"] == 7.5
    assert stats["iqr"] == 0.0


def test_summarise_empty_is_none() -> None:
    assert summarise([]) is None


def test_paired_delta_sign_convention() -> None:
    assert paired_delta(100.0, 50.0) == pytest.approx(0.5)
    assert paired_delta(100.0, 120.0) == pytest.approx(-0.2)
    assert paired_delta(0.0, 50.0) == 0.0


def test_break_even_none_when_not_cheaper() -> None:
    assert break_even_uses(build_ms=1000.0, baseline_ms=50.0, candidate_ms=60.0) is None
    assert break_even_uses(build_ms=1000.0, baseline_ms=50.0, candidate_ms=50.0) is None


def test_break_even_matches_review_example() -> None:
    """12-minute staging saving 90 s/epoch breaks even at 8 epochs."""
    build_ms = 12 * 60 * 1000
    assert break_even_uses(
        build_ms, baseline_ms=90_001.0, candidate_ms=1.0
    ) == pytest.approx(8.0)


def test_useful_mib_s() -> None:
    assert useful_mib_s(2**20, 1000.0) == pytest.approx(1.0)
    assert useful_mib_s(2 * 2**20, 500.0) == pytest.approx(4.0)
    assert useful_mib_s(1000, 0.0) == 0.0
