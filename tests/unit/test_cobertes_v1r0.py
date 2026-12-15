"""MCSC cobertes v1r0 class table and palette."""

from __future__ import annotations

import json

import numpy as np
import xarray as xr

from geoaicubes.demo.cobertes_v1r0 import (
    ICGC_COBERTES_V1R0_CLASSES,
    assert_mcsc_metadata_consistency,
    mcsc_v1r0_palette_rgba,
)
from geoaicubes.io.zarr_derive import attach_categorical_metadata


def test_mcsc_table_and_palette_aligned() -> None:
    assert_mcsc_metadata_consistency()
    pal = mcsc_v1r0_palette_rgba()
    assert len(pal) == 42
    assert pal[0][3] == 0
    assert pal[1][:3] == (255, 255, 0)
    assert pal[41][:3] == (0, 210, 210)


def test_attach_full_mcsc_metadata_legend_count() -> None:
    ds = xr.Dataset({"data": (("y", "x"), np.array([[1, 21]], dtype=np.uint8))})
    out = attach_categorical_metadata(
        ds,
        "data",
        ICGC_COBERTES_V1R0_CLASSES,
        palette_rgba=mcsc_v1r0_palette_rgba(),
    )
    legend = json.loads(out["data"].attrs["geoaicubes_legend"])
    assert len(legend) == 41
    assert legend[0]["value"] == 1
    assert legend[0]["label"] == ICGC_COBERTES_V1R0_CLASSES[1]
