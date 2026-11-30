"""Frozen benchmark selections. The hash goes into every result row."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MANIFEST_VERSION = "v1"

# Verified against data/updated on 2026-11-30.
#
# grid     resolution  shape (y, x)     CRS        outer shard (y, x)
# orto     0.25 m      78400 x 128000   25831      (4096, 4096)
# grid1m   1 m         19600 x  32000   25831      (2048, 4096)
# s2       10 m         1960 x   3200   32631      (1024, 1024)
#
# Shard shapes matter: they are the unit of one stored object, and over HTTP
# each one costs an index fetch plus a range fetch.
GRID_SPEC: dict[str, dict[str, Any]] = {
    "orto": {
        "extent": (78400, 128000),
        "shard": (4096, 4096),
        "anchor": (40000, 60000),
    },
    "grid1m": {
        "extent": (19600, 32000),
        "shard": (2048, 4096),
        "anchor": (4000, 5000),
    },
    "s2": {"extent": (1960, 3200), "shard": (1024, 1024), "anchor": (900, 1500)},
}

GRID_EXTENT: dict[str, tuple[int, int]] = {
    grid: spec["extent"] for grid, spec in GRID_SPEC.items()
}

# Candidate window sizes. Each grid keeps only the sizes that fit its extent.
SIZES: tuple[int, ...] = (256, 1024, 2560)

# Field bounds per grid, verified against the ICGC gpkgs reprojected from
# EPSG:32631 to EPSG:25831 and rasterised against each store's own origin
# (x0=427000, y0=4630900). Pixel index = floor((coord - x0) / res).
FIELD_BOUNDS: dict[str, dict[str, tuple[int, int, int, int]]] = {
    "Field1": {
        "grid1m": (16015, 28640, 16227, 28880),
        "s2": (1601, 2864, 1623, 2888),
    },
    "Field2": {
        "grid1m": (17195, 23561, 17595, 23831),
        "s2": (1719, 2356, 1760, 2384),
    },
}

# bands coord order is ["B02","B03","B04","B05","B06","B07","B08","B8A","B11","B12"]
S2_RED, S2_NIR = 2, 6

WINDOW_KINDS: tuple[str, ...] = ("aligned", "chunk_cross", "shard_cross", "edge")


@dataclass(frozen=True)
class Window:
    grid: str
    kind: str
    y0: int
    x0: int
    size: int

    @property
    def indexers(self) -> dict[str, slice]:
        return {
            "y": slice(self.y0, self.y0 + self.size),
            "x": slice(self.x0, self.x0 + self.size),
        }


@dataclass(frozen=True)
class Field:
    name: str
    grid: str
    y0: int
    x0: int
    y1: int
    x1: int

    @property
    def indexers(self) -> dict[str, slice]:
        return {"y": slice(self.y0, self.y1), "x": slice(self.x0, self.x1)}


def fields_for(profile_grid: str) -> tuple[Field, ...]:
    """Field ROIs expressed on one store's grid."""
    return tuple(
        Field(name, profile_grid, *bounds[profile_grid])
        for name, bounds in FIELD_BOUNDS.items()
        if profile_grid in bounds
    )


def sizes_for(grid: str) -> tuple[int, ...]:
    height, width = GRID_SPEC[grid]["extent"]
    return tuple(size for size in SIZES if size <= min(height, width))


def window_anchor(grid: str, kind: str, size: int) -> tuple[int, int]:
    """Top-left pixel for one (grid, kind, size), always inside the extent.

    ``aligned``   window fits inside a single stored object where the shard is
                  large enough, so it measures pure decode cost.
    ``shard_cross`` derived from the grid's real shard shape so it genuinely
                  straddles an object boundary.
    ``edge``      measured back from the far corner.
    """
    spec = GRID_SPEC[grid]
    height, width = spec["extent"]
    shard_y, shard_x = spec["shard"]
    anchor_y, anchor_x = spec["anchor"]

    if kind == "aligned":
        # Snap to the shard block that contains the base anchor.
        y0 = (anchor_y // shard_y) * shard_y
        x0 = (anchor_x // shard_x) * shard_x
    elif kind == "chunk_cross":
        y0, x0 = anchor_y + 300, anchor_x + 300
    elif kind == "shard_cross":
        y0, x0 = shard_y - size // 2, shard_x - size // 2
    elif kind == "edge":
        y0, x0 = height - size, width - size
    else:
        raise ValueError(f"Unknown window kind: {kind!r}")

    return (
        max(0, min(y0, height - size)),
        max(0, min(x0, width - size)),
    )


def fits_one_shard(grid: str, size: int) -> bool:
    """True when a square window of *size* can sit inside a single stored object."""
    return size <= min(GRID_SPEC[grid]["shard"])


def build_windows() -> tuple[Window, ...]:
    return tuple(
        Window(grid=grid, kind=kind, y0=y0, x0=x0, size=size)
        for grid in GRID_SPEC
        for kind in WINDOW_KINDS
        for size in sizes_for(grid)
        for y0, x0 in [window_anchor(grid, kind, size)]
    )


def crosses_shard(grid: str, window: Window) -> bool:
    """True when the window straddles a stored-object boundary on either axis."""
    shard_y, shard_x = GRID_SPEC[grid]["shard"]
    y0, y1 = window.y0, window.y0 + window.size - 1
    x0, x1 = window.x0, window.x0 + window.size - 1
    return (y0 // shard_y != y1 // shard_y) or (x0 // shard_x != x1 // shard_x)


@dataclass(frozen=True)
class ScenarioManifest:
    """One frozen request list. Every run records ``sha256()``."""

    version: str = MANIFEST_VERSION
    windows: tuple[Window, ...] = ()
    fields: tuple[Field, ...] = ()
    series_positions: tuple[int, ...] = ()
    series_bands: tuple[int, int] = (S2_RED, S2_NIR)
    chips: tuple[tuple[int, int], ...] = ()
    chip_size: int = 256
    chip_bands: tuple[int, ...] = (S2_RED, S2_NIR)
    tiles: tuple[tuple[int, int, int], ...] = ()
    tile_lonlat: tuple[float, float] = (2.42, 41.75)
    tile_zooms: tuple[int, ...] = (10, 13, 14, 16)
    seeds: tuple[int, ...] = field(default=(0, 1, 2))

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    def sha256(self) -> str:
        blob = json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    @classmethod
    def load(cls, path: Path | str) -> ScenarioManifest:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            version=raw.get("version", MANIFEST_VERSION),
            windows=tuple(Window(**w) for w in raw.get("windows", ())),
            fields=tuple(Field(**f) for f in raw.get("fields", ())),
            series_positions=tuple(raw.get("series_positions", ())),
            series_bands=tuple(raw.get("series_bands", (S2_RED, S2_NIR))),  # type: ignore[arg-type]
            chips=tuple(tuple(c) for c in raw.get("chips", ())),  # type: ignore[misc]
            chip_size=int(raw.get("chip_size", 256)),
            chip_bands=tuple(raw.get("chip_bands", (S2_RED, S2_NIR))),
            tiles=tuple(tuple(t) for t in raw.get("tiles", ())),  # type: ignore[misc]
            tile_lonlat=tuple(raw.get("tile_lonlat", (2.42, 41.75))),  # type: ignore[arg-type]
            tile_zooms=tuple(raw.get("tile_zooms", (10, 13, 14, 16))),
            seeds=tuple(raw.get("seeds", (0, 1, 2))),
        )

    def write(self, path: Path | str) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_json(), indent=2) + "\n", encoding="utf-8")
        return target

    def fields_for_grid(self, grid: str) -> tuple[Field, ...]:
        """Fields lying on *grid*; the same ROI lives at different pixel coords."""
        return tuple(field for field in self.fields if field.grid == grid)


def valid_s2_positions(time_values: Any) -> tuple[int, ...]:
    """Indices of real dates in the S2 time axis.

    The store has 240 steps but only ~22 hold data; the rest are ``NaT`` and
    all-zero. Never ``slice(0, n)`` for a series — derive from the valid mask.
    """
    import numpy as np

    arr = np.asarray(time_values).astype("datetime64[ns]")
    return tuple(int(i) for i in np.flatnonzero(~np.isnat(arr)))


def build_default_manifest(s2_time_values: Any) -> ScenarioManifest:
    """Full v1 selection set: every grid, every kind, every size that fits."""
    return ScenarioManifest(
        windows=build_windows(),
        fields=fields_for("s2"),
        series_positions=valid_s2_positions(s2_time_values),
    )


def build_quick_manifest(s2_time_values: Any) -> ScenarioManifest:
    """Representative subset for fast iteration (~1 s local, ~1 min cloud).

    One interior window per grid at 256 px, one shard-crossing window on the
    largest grid, and the shorter field series. Enough to exercise the reader
    axis, the sharding tax and temporal reads without walking every size.
    """
    windows = tuple(
        w
        for w in build_windows()
        if (w.kind == "aligned" and w.size == 256)
        or (w.grid == "orto" and w.kind == "shard_cross" and w.size == 256)
    )
    positions = valid_s2_positions(s2_time_values)
    return ScenarioManifest(
        windows=windows,
        fields=fields_for("s2")[:1],
        series_positions=positions[:4] or positions,
    )
