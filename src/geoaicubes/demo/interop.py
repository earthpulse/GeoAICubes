"""Demo-specific wiring for notebooks/06 (Field windows, catalog paths)."""

from __future__ import annotations

from pathlib import Path

import pystac

from geoaicubes.config import project_root
from geoaicubes.interop.subset import CubeSubset, spatial_extent_to_wgs84
from geoaicubes.perf.manifest import FIELD_BOUNDS

# Sentinel-2 demo grid (EPSG:32631, 10 m) — matches ICGC delivery metadata.
S2_ORIGIN_X = 427_000.0
S2_ORIGIN_Y = 4_630_900.0
S2_RES = 10.0

DEMO_SENTINEL_ITEM_ID = "Geodatacube_S22024_2025"
CDSE_SENTINEL2_L2A_STAC = (
    "https://stac.dataspace.copernicus.eu/v1/collections/sentinel-2-l2a/"
)
NDVI_RED_NIR = ("B04", "B08")


def catalog_dir(root: Path | None = None) -> Path:
    return (root or project_root()) / "catalog"


def sentinel_item_path(root: Path | None = None) -> Path:
    return catalog_dir(root) / "items" / f"{DEMO_SENTINEL_ITEM_ID}.json"


def load_demo_sentinel_item(root: Path | None = None) -> pystac.Item:
    return pystac.Item.from_file(str(sentinel_item_path(root)))


def resolve_demo_sentinel_zarr(root: Path | None = None) -> Path:
    base = root or project_root()
    for rel in (
        f"data/updated/{DEMO_SENTINEL_ITEM_ID}.zarr",
        f"data/GEODATACUBE_ZARR_openEO/{DEMO_SENTINEL_ITEM_ID}.zarr",
    ):
        path = base / rel
        if path.is_dir():
            return path
    msg = (
        f"Demo Sentinel Zarr {DEMO_SENTINEL_ITEM_ID} not found under "
        "data/updated or delivery path."
    )
    raise FileNotFoundError(msg)


def field_yx_slices(field: str) -> tuple[slice, slice]:
    y0, x0, y1, x1 = FIELD_BOUNDS[field]["s2"]
    return slice(y0, y1), slice(x0, x1)


def field_spatial_extent_utm(field: str = "Field1") -> dict[str, float]:
    y_slice, x_slice = field_yx_slices(field)
    west = S2_ORIGIN_X + x_slice.start * S2_RES
    east = S2_ORIGIN_X + x_slice.stop * S2_RES
    north = S2_ORIGIN_Y - y_slice.start * S2_RES
    south = S2_ORIGIN_Y - y_slice.stop * S2_RES
    return {
        "west": west,
        "south": south,
        "east": east,
        "north": north,
        "crs": "EPSG:32631",
    }


def demo_cube_subset(
    *,
    field: str = "Field1",
    month_start: str = "2024-06-01",
    month_end: str = "2024-07-01",
) -> CubeSubset:
    spatial = field_spatial_extent_utm(field)
    return CubeSubset(temporal_extent=(month_start, month_end), spatial_extent=spatial)


def demo_subset_wgs84(subset: CubeSubset) -> dict[str, float]:
    return spatial_extent_to_wgs84(subset.spatial_extent)
