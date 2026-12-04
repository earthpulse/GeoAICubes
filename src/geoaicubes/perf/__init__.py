"""D1.3 performance measurement: readers, layouts, scenarios, reports.

Storage layout and reader configuration are independent axes. Never average
latency across readers — the ranking inverts between window reads and the
viewer tile path (see ``readers.py``).
"""

from __future__ import annotations

from geoaicubes.perf.manifest import (
    MANIFEST_VERSION,
    ScenarioManifest,
    build_default_manifest,
    valid_s2_positions,
)
from geoaicubes.perf.readers import READERS, ReaderSpec, inner_chunk_map, open_handle
from geoaicubes.perf.rows import RunRow, read_rows, write_rows
from geoaicubes.perf.zarr_inventory import zarr_perf_inventory

__all__ = [
    "MANIFEST_VERSION",
    "READERS",
    "ReaderSpec",
    "RunRow",
    "ScenarioManifest",
    "build_default_manifest",
    "inner_chunk_map",
    "open_handle",
    "read_rows",
    "valid_s2_positions",
    "write_rows",
    "zarr_perf_inventory",
]
