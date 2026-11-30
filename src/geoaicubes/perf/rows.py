"""The single result row every scenario yields."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FIELDS: tuple[str, ...] = (
    "run_id",
    "manifest_sha",
    "scenario",
    "case_id",
    "store",
    "layout_id",
    "reader_id",
    "backend",
    "cache",
    "workers",
    "repeat",
    "elapsed_ms",
    "useful_bytes",
    "wire_bytes",
    "roundtrips",
    "index_fetches",
    "range_fetches",
    "peak_rss_mb",
    "peak_rss_delta_mb",
    "p50_ms",
    "p95_ms",
    "payload_bytes",
    "unit",
    "units_per_s",
    "status",
    "result_hash",
    "error",
)


@dataclass
class RunRow:
    run_id: str
    manifest_sha: str
    scenario: str
    case_id: str
    store: str
    layout_id: str
    reader_id: str
    backend: str
    cache: str
    workers: int
    repeat: int
    elapsed_ms: float
    useful_bytes: int = 0
    wire_bytes: int = 0
    roundtrips: int = 0
    index_fetches: int = 0
    range_fetches: int = 0
    peak_rss_mb: float = 0.0
    peak_rss_delta_mb: float = 0.0

    # Workload-level reporting. ``elapsed_ms`` stays the wall time of a repeat;
    # these describe a batch of sub-operations (tiles, chips, series) so a
    # viewer screen or a training epoch is comparable across backends.
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    payload_bytes: int = 0
    unit: str = ""
    units_per_s: float = 0.0
    status: str = "ok"
    result_hash: str = ""
    error: str = ""

    @property
    def effective_mb_s(self) -> float:
        """Throughput on bytes actually transferred, not just logical bytes."""
        if self.elapsed_ms <= 0:
            return 0.0
        return round((self.wire_bytes / 1e6) / (self.elapsed_ms / 1000), 3)

    @property
    def amplification(self) -> float:
        """Wire bytes divided by logical bytes requested.

        Meaningless for sub-kilobyte reads (a 1-px probe against a whole-chunk
        decode gives ratios in the thousands); reporters should gate on size.
        """
        return self.wire_bytes / self.useful_bytes if self.useful_bytes else 0.0


def write_rows(path: Path | str, rows: list[RunRow]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(FIELDS))
        writer.writeheader()
        for row in rows:
            writer.writerow({name: getattr(row, name) for name in FIELDS})
    return target


def read_rows(path: Path | str) -> list[dict[str, Any]]:
    with Path(path).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))
