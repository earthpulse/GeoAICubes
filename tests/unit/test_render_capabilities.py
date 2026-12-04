"""Unit tests for metadata-driven render capability inference."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from geoaicubes.config import get_store_access_from_env
from geoaicubes.demo.icgc_derived import UPDATED_STORES
from geoaicubes.io.inventory import open_dataset_for_tests
from geoaicubes.demo.icgc_derived import DEMO_COBERTES_CLASSES
from geoaicubes.io.render import (
    infer_render_capability,
    infer_store_render_capabilities,
)
from geoaicubes.io.zarr_derive import attach_categorical_metadata


@pytest.fixture(scope="module")
def demo_ds():
    access = get_store_access_from_env()
    assert access.local is not None
    root = access.local.local_zarr_root()
    if not root.is_dir():
        pytest.skip(f"Demo Zarr root not found: {root}")
    store_id = UPDATED_STORES["orto"]
    path = root / store_id
    if not path.is_dir():
        pytest.skip(f"Missing {store_id}")
    return open_dataset_for_tests(access, store_id)


def test_sentinel_infers_b04_b03_b02_rgb() -> None:
    bands = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"]
    data = np.zeros((len(bands), 4, 4), dtype="uint16")
    ds = xr.Dataset(
        {"data": (("bands", "y", "x"), data)},
        coords={"bands": bands, "y": np.arange(4), "x": np.arange(4)},
    )
    cap = infer_render_capability(ds, "data", None)
    assert cap is not None
    assert cap.defaults.sel["bands"] == ["B04", "B03", "B02"]


def test_orto_infers_named_rgb_bands(demo_ds) -> None:
    caps = infer_store_render_capabilities(demo_ds, None)
    demo_ds.close()
    cap = caps["data"]
    assert "rgb" in cap.modes
    assert cap.defaults.mode == "rgb"
    assert cap.defaults.sel["bands"] == ["RED", "GRN", "BLU"]
    assert cap.defaults.bidx == [1, 2, 3]


def test_categorical_capability_reads_geoaicubes_attrs() -> None:
    ds = xr.Dataset(
        {"data": (("y", "x"), np.array([[1, 2], [0, 1]], dtype=np.uint8))},
    )
    enriched = attach_categorical_metadata(
        ds,
        "data",
        {0: "nodata", 1: "forest", 2: "water"},
        long_name="demo",
    )
    cap = infer_render_capability(enriched, "data", None)
    assert cap is not None
    assert cap.defaults.mode == "categorical"
    assert cap.legend[0].label == "forest"
    assert cap.defaults.colormap is not None
    assert set(cap.defaults.colormap) >= {0, 1, 2}


def test_cobertes_infers_categorical() -> None:
    access = get_store_access_from_env()
    assert access.local is not None
    store_id = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr"
    path = access.local.local_zarr_root() / store_id
    if not path.is_dir():
        pytest.skip("cobertes store missing")
    ds = open_dataset_for_tests(access, store_id)
    cap = infer_render_capability(ds, "data", None)
    ds.close()
    assert cap is not None
    assert cap.defaults.mode == "categorical"
    assert cap.defaults.colormap
    assert len(cap.legend) > 0
    assert cap.legend[0].label == DEMO_COBERTES_CLASSES[1]
    assert len(cap.legend) >= 40
    assert cap.defaults.colormap[1] == [255, 255, 0, 255]
