"""Live progress logging for benchmark runs."""

from __future__ import annotations

import logging

from geoaicubes.perf.rows import RunRow

logger = logging.getLogger(__name__)


def _bytes(n: int) -> str:
    """Human size that keeps sub-kilobyte reads honest."""
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} kB"
    return f"{n / 1024**2:.2f} MB"


def format_row(row: RunRow) -> str:
    """One compact line per measured case."""
    parts = [
        f"{row.scenario}/{row.case_id}",
        row.store,
        f"reader={row.reader_id}",
        f"{row.elapsed_ms:.1f} ms",
        f"useful={_bytes(row.useful_bytes)}",
        f"wire={_bytes(row.wire_bytes)}",
        f"RT={row.roundtrips}",
        f"idx={row.index_fetches}",
    ]
    # Amplification is only meaningful once the read is bigger than a pixel:
    # a 1-byte request against a whole-chunk decode is arithmetic noise.
    if row.useful_bytes and row.useful_bytes >= 1024:
        parts.append(f"amp={row.amplification:.1f}x")
    if row.p95_ms:
        parts.append(f"p95={row.p95_ms:.0f} ms")
    if row.unit and row.units_per_s:
        parts.append(f"{row.units_per_s:g} {row.unit}/s")
    if row.payload_bytes:
        parts.append(f"payload={_bytes(row.payload_bytes)}")
    if row.peak_rss_delta_mb:
        parts.append(f"rss+={row.peak_rss_delta_mb:.0f} MB")
    if row.status != "ok":
        parts.append(f"status={row.status}")
    return " | ".join(parts)


def log_row(row: RunRow) -> None:
    logger.info("  %s", format_row(row))


def log_phase(message: str, **fields: object) -> None:
    suffix = "".join(f" {k}={v}" for k, v in fields.items())
    logger.info("%s%s", message, suffix)
