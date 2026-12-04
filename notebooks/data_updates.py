"""Notebook shim — ICGC demo derivations live in ``geoaicubes.demo.icgc_derived``."""

from __future__ import annotations

from geoaicubes.demo import icgc_derived as _icgc
from geoaicubes.io import zarr_derive as zd

DEFAULT_OUTPUT_ROOT = _icgc.default_output_root()
resolve_source_root = _icgc.resolve_source_root
UPDATED_STORES = _icgc.UPDATED_STORES
DEMO_ORTO_BANDS = _icgc.DEMO_ORTO_BANDS
DEMO_S2_BAND_NAMES = _icgc.DEMO_S2_BAND_NAMES
DEMO_COBERTES_CLASSES = _icgc.DEMO_COBERTES_CLASSES
ICGC_COBERTES_V1R0_CLASSES = _icgc.ICGC_COBERTES_V1R0_CLASSES

assign_band_labels = zd.assign_band_labels
merge_on_time = zd.merge_on_time
encoding_from_template = zd.encoding_from_template
write_zarr_v3 = zd.write_zarr_v3

build_orto_merged = _icgc.build_orto_merged
build_ndsm_merged = _icgc.build_ndsm_merged
build_sentinel_renamed = _icgc.build_sentinel_renamed
build_cobertes_merged = _icgc.build_cobertes_merged
build_cobertes_with_legend = _icgc.build_cobertes_with_legend
build_all = _icgc.build_all


def rename_orto_bands(ds):
    return zd.assign_band_labels(ds, DEMO_ORTO_BANDS)