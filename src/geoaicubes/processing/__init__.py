"""Offline AI, classification, and change-map processing (D2.2+).

Core helpers are storage-agnostic: pass block readers backed by Zarr, COG, or RAM.

**Names are resolved lazily** (PEP 562). ``inference`` pulls in ``joblib`` and
``patches`` pulls in the pandas/tqdm stack, neither of which the API image installs -
it is built with ``uv sync --no-dev`` and deliberately stays small. An eager
``from geoaicubes.processing.inference import ...`` here would make
``import geoaicubes.processing.change`` fail there, which is exactly what happened when
the change-tile route first tried to import it: the whole API refused to start with
``ModuleNotFoundError: joblib``.

Lazy attribute access keeps ``from geoaicubes.processing import
predict_patch_features_on_grid`` working for notebooks while letting the API import only
the module it needs (``processing.change``, numpy-only).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from geoaicubes.processing.change import (
    MODE_CHANGED,
    MODE_SAME,
    MODES,
    change_mask,
    changed_fraction,
)
from geoaicubes.processing.labels import (
    BlockReader2D,
    ClassPixelSamples,
    array_block_reader,
    count_histogram_2d,
    sample_balanced_classes,
    sample_balanced_from_array,
)

if TYPE_CHECKING:  # pragma: no cover - typing only, never executed at runtime
    from geoaicubes.processing.inference import (
        PredictFn,
        ReadBlockFactory,
        iter_coarse_blocks,
        predict_patch_features_on_grid,
        sklearn_predict_fn,
    )
    from geoaicubes.processing.patches import (
        BlockReader3D,
        PatchTileGroup,
        coarse_to_fine_window,
        dataarray_block_reader,
        extract_patch_features,
        group_patch_reads,
        labeled_patch_feature_dataframe,
        patch_feature_names,
        volume_block_reader,
    )

#: Attribute -> defining submodule, for the lazily resolved members.
_LAZY: dict[str, str] = {
    "PredictFn": "inference",
    "ReadBlockFactory": "inference",
    "iter_coarse_blocks": "inference",
    "predict_patch_features_on_grid": "inference",
    "sklearn_predict_fn": "inference",
    "BlockReader3D": "patches",
    "PatchTileGroup": "patches",
    "coarse_to_fine_window": "patches",
    "dataarray_block_reader": "patches",
    "extract_patch_features": "patches",
    "group_patch_reads": "patches",
    "labeled_patch_feature_dataframe": "patches",
    "patch_feature_names": "patches",
    "volume_block_reader": "patches",
}


def __getattr__(name: str) -> Any:
    """Import a heavy member on first access; see the module docstring."""
    module_name = _LAZY.get(name)
    if module_name is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    from importlib import import_module

    module = import_module(f"{__name__}.{module_name}")
    value = getattr(module, name)
    # Cache it so a second access does not repeat the import lookup.
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)


__all__ = [
    "MODES",
    "MODE_CHANGED",
    "MODE_SAME",
    "BlockReader2D",
    "BlockReader3D",
    "ClassPixelSamples",
    "PatchTileGroup",
    "PredictFn",
    "ReadBlockFactory",
    "array_block_reader",
    "change_mask",
    "changed_fraction",
    "coarse_to_fine_window",
    "count_histogram_2d",
    "dataarray_block_reader",
    "extract_patch_features",
    "group_patch_reads",
    "iter_coarse_blocks",
    "labeled_patch_feature_dataframe",
    "patch_feature_names",
    "predict_patch_features_on_grid",
    "sample_balanced_classes",
    "sample_balanced_from_array",
    "sklearn_predict_fn",
    "volume_block_reader",
]
