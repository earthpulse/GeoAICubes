"""Markdown report from baseline rows."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from geoaicubes.perf.stats import latency_floor_ms, summarise, useful_mib_s


def build_report(
    rows: list[dict[str, Any]], *, rtt_ms: float | None, backend: str
) -> str:
    """Per-(scenario, reader) latency, amplification and latency floor."""
    elapsed: dict[tuple, list[float]] = defaultdict(list)
    amps: dict[tuple, list[float]] = defaultdict(list)
    roundtrips: dict[tuple, int] = defaultdict(int)
    useful: dict[tuple, int] = defaultdict(int)

    for row in rows:
        if row["status"] != "ok":
            continue
        key = (row["scenario"], row["case_id"], row["store"], row["reader_id"])
        elapsed[key].append(float(row["elapsed_ms"]))
        useful_total = int(row["useful_bytes"])
        useful[key] += useful_total
        if useful_total:
            amps[key].append(int(row["wire_bytes"]) / useful_total)
        roundtrips[key] = max(roundtrips[key], int(row["roundtrips"]))

    rtt_label = f"{rtt_ms:.1f} ms" if rtt_ms else "n/a (local — no network RTT)"
    lines = [
        f"## Baseline — backend `{backend}`",
        "",
        f"RTT: {rtt_label}",
        "",
        "| Scenario | Case | Store | Reader | median ms | p95 ms | n | amp "
        "| RT | floor ms | MiB/s |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key in sorted(elapsed):
        scenario, case, store, reader = key
        stats = summarise(elapsed[key])
        if stats is None:
            continue
        # Amplification is arithmetic noise for sub-kilobyte probes.
        meaningful = amps[key] and (useful[key] / max(stats["n"], 1)) >= 1024
        amp = sum(amps[key]) / len(amps[key]) if meaningful else 0.0
        amp_cell = f"{amp:.1f}x" if meaningful else "n/a"
        floor = latency_floor_ms(roundtrips[key], rtt_ms)
        throughput = useful_mib_s(useful[key] / max(stats["n"], 1), stats["median"])
        floor_cell = f"{floor:.0f}" if floor is not None else "—"
        lines.append(
            f"| {scenario} | {case} | {store} | `{reader}` | {stats['median']:.1f} | "
            f"{stats['p95']:.1f} | {stats['n']} | {amp_cell} | {roundtrips[key]} | "
            f"{floor_cell} | {throughput:.1f} |"
        )
    return "\n".join(lines) + "\n"


def reader_ranking(rows: list[dict[str, Any]], scenario: str) -> str:
    """Fastest reader per (store, case). The winner flips between I1 and V1."""
    best: dict[tuple[str, str], tuple[float, str]] = {}
    for row in rows:
        if row["status"] != "ok" or row["scenario"] != scenario:
            continue
        key = (row["store"], row["case_id"])
        ms = float(row["elapsed_ms"])
        if key not in best or ms < best[key][0]:
            best[key] = (ms, row["reader_id"])
    lines = [
        f"### Fastest reader — {scenario}",
        "",
        "| Store | Case | Fastest reader | median ms |",
        "|---|---|---|---:|",
    ]
    for (store, case), (ms, reader) in sorted(best.items()):
        lines.append(f"| {store} | {case} | `{reader}` | {ms:.1f} |")
    return "\n".join(lines) + "\n"


def build_document(
    *,
    local_rows: list[dict[str, Any]],
    local_rtt: float | None,
    s3_rows: list[dict[str, Any]] | None = None,
    s3_rtt: float | None = None,
    env_records: dict[str, Any] | None = None,
) -> str:
    parts = [
        "# D1.3 baseline — measured read/process behaviour",
        "",
        "Reference numbers for the **unmodified** demo stores in `data/updated/`.",
        "Every layout candidate is compared against these. Scenario ids follow",
        "`references/geodatacubes-performance-review.md`.",
        "",
        "## Reader axis is not optional",
        "",
        "Storage layout and reader configuration are independent. On the orto store",
        "a 256^2 single-band window costs ~4.8 ms with `chunks=None` and ~18.5 ms",
        "with Dask, because Dask spends ~15 ms building a graph over 4096-wide",
        "chunk tuples. Through the viewer tile path the ranking **inverts**",
        "(z13 ~3.4 s dask vs ~56 s numpy). Latency is therefore never averaged",
        "across readers.",
        "",
    ]
    if local_rows:
        parts.append(build_report(local_rows, rtt_ms=local_rtt, backend="local"))
    if s3_rows:
        parts.append(build_report(s3_rows, rtt_ms=s3_rtt, backend="s3"))
        parts.append(
            "`floor ms` is round-trips x measured RTT — arithmetic, not a "
            "measurement. A layout needing 44 round-trips cannot serve that read "
            "faster on that endpoint regardless of bytes.\n"
        )
    if env_records:
        parts.extend(
            ["## Run environment", "", "```json", _json(env_records), "```", ""]
        )
    return "\n".join(parts)


def _json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, indent=2, default=str)
