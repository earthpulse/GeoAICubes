"""Report rendering from row dicts (no I/O, no measurements)."""

from __future__ import annotations

from typing import Any

from geoaicubes.perf.report import build_document, build_report, reader_ranking


def _row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "run_id": "r1",
        "manifest_sha": "abc123",
        "scenario": "I1",
        "case_id": "aligned_single_256",
        "store": "orto",
        "layout_id": "baseline",
        "reader_id": "numpy",
        "backend": "local",
        "cache": "warm",
        "workers": 1,
        "repeat": 0,
        "elapsed_ms": 4.8,
        "useful_bytes": 65_536,
        "wire_bytes": 933_964,
        "roundtrips": 2,
        "index_fetches": 1,
        "range_fetches": 1,
        "peak_rss_mb": 100.0,
        "status": "ok",
        "result_hash": "deadbeef",
        "error": "",
    }
    base.update(overrides)
    return base


def test_report_has_a_row_per_case() -> None:
    rows = [_row(), _row(elapsed_ms=5.2, repeat=1)]
    report = build_report(rows, rtt_ms=None, backend="local")
    assert "| I1 | aligned_single_256 | orto | `numpy` |" in report
    assert "5.0" in report  # median of 4.8 and 5.2


def test_report_shows_amplification() -> None:
    report = build_report([_row()], rtt_ms=None, backend="local")
    assert "14.3x" in report


def test_report_shows_latency_floor_only_with_rtt() -> None:
    with_rtt = build_report([_row()], rtt_ms=28.6, backend="s3")
    assert "57" in with_rtt  # 2 round-trips x 28.6 ms
    without_rtt = build_report([_row()], rtt_ms=None, backend="local")
    assert "—" in without_rtt


def test_error_rows_are_excluded() -> None:
    rows = [_row(status="error", error="boom")]
    report = build_report(rows, rtt_ms=None, backend="local")
    assert "aligned_single_256" not in report


def test_reader_ranking_picks_the_fastest() -> None:
    rows = [
        _row(reader_id="numpy", elapsed_ms=4.8),
        _row(reader_id="dask-native", elapsed_ms=18.5),
    ]
    ranking = reader_ranking(rows, "I1")
    assert "`numpy`" in ranking
    assert "4.8" in ranking


def test_document_includes_reader_caveat() -> None:
    doc = build_document(local_rows=[_row()], local_rtt=None)
    assert "inverts" in doc
    assert "Baseline — backend `local`" in doc


def test_document_includes_s3_section_when_given() -> None:
    doc = build_document(
        local_rows=[_row()],
        local_rtt=None,
        s3_rows=[_row(backend="s3")],
        s3_rtt=28.6,
    )
    assert "backend `s3`" in doc
    assert "round-trips x measured RTT" in doc
