"""Offline AI, classification, and change-map processing (D2.2+).

Core helpers are storage-agnostic: pass block readers backed by Zarr, COG, or RAM.
"""

from geoaicubes.processing.labels import (
    BlockReader2D,
    ClassPixelSamples,
    array_block_reader,
    count_histogram_2d,
    sample_balanced_classes,
    sample_balanced_from_array,
)
from geoaicubes.processing.patches import (
    BlockReader3D,
    PatchTileGroup,
    coarse_to_fine_window,
    extract_patch_features,
    group_patch_reads,
    labeled_patch_feature_dataframe,
    patch_feature_names,
    volume_block_reader,
)

__all__ = [
    "BlockReader2D",
    "BlockReader3D",
    "ClassPixelSamples",
    "PatchTileGroup",
    "array_block_reader",
    "coarse_to_fine_window",
    "count_histogram_2d",
    "extract_patch_features",
    "group_patch_reads",
    "labeled_patch_feature_dataframe",
    "patch_feature_names",
    "sample_balanced_classes",
    "sample_balanced_from_array",
    "volume_block_reader",
]