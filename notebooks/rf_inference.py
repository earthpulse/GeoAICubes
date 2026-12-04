#!/usr/bin/env python3
"""Demo RF full-grid inference and Zarr export (suitable for ``tsp``)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

NOTEBOOKS_DIR = Path(__file__).resolve().parent
ARTIFACTS_DIR = NOTEBOOKS_DIR / "artifacts"
if str(NOTEBOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(NOTEBOOKS_DIR))

from geoaicubes import load_cube
from geoaicubes.io.cube_write import (
    single_time_raster_dataset,
    write_base_cube,
)
from geoaicubes.processing import (
    dataarray_block_reader,
    predict_patch_features_on_grid,
)
from geoaicubes.processing.inference import iter_coarse_blocks
from utils import load_patch_classifier_artifact

log = logging.getLogger(__name__)

# Picklable store config for process-pool workers (set before parallel infer).
_ORTO_STORE = "Geodatacube_orto_2024_2025.zarr"
_ORTO_TIME_INDEX = 1


def configure_orto_reader(store_id: str, *, time_index: int) -> None:
    """Set module-level orto source used by :func:`orto_read_block_factory`."""
    global _ORTO_STORE, _ORTO_TIME_INDEX
    _ORTO_STORE = store_id
    _ORTO_TIME_INDEX = time_index


def orto_read_block_factory():
    """One Zarr reader per worker process (picklable top-level factory)."""
    # chunks={} keeps Dask aligned to Zarr — chunks=None would load ~40 GiB orto RAM.
    da = load_cube(_ORTO_STORE, chunks={})["data"].isel(time=_ORTO_TIME_INDEX)
    return dataarray_block_reader(da)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--artifact",
        type=Path,
        default=NOTEBOOKS_DIR / "artifacts/rf_landcover_orto_patch4.joblib",
        help="Joblib bundle from notebook RF training",
    )
    p.add_argument(
        "--cobertes-store",
        default="GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
        help="Template cube for grid shape and metadata",
    )
    p.add_argument(
        "--orto-store",
        default="Geodatacube_orto_2024_2025.zarr",
        help="Orto cube for inference features",
    )
    p.add_argument(
        "--orto-time-index",
        type=int,
        default=1,
        help="Orto time index (1 = 2025 in merged demo cube)",
    )
    p.add_argument(
        "--out-store",
        type=Path,
        default=ARTIFACTS_DIR / "GeoDataCube_cobertes-rf-orto-2025.zarr",
        help="Output Zarr path (default: notebooks/artifacts/...)",
    )
    p.add_argument("--fine-per-coarse", type=int, default=4)
    p.add_argument("--block-size", type=int, default=512)
    p.add_argument("--group-tile", type=int, default=128)
    p.add_argument(
        "--block-workers",
        type=int,
        default=1,
        help=(
            "Process pool size for spatial blocks (default: 1). "
            "The demo RF joblib is multi-GB in RAM per process; "
            "use slab threads (--slab-workers) instead of many block workers."
        ),
    )
    p.add_argument(
        "--slab-workers",
        type=int,
        default=None,
        help="Threads per block for orto slab reads (default: all CPUs if block-workers=1)",
    )
    p.add_argument(
        "--inference-time",
        default="2025-01-01T00:00:00",
        help="Time coordinate for output raster",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=10,
        metavar="N",
        help="Max spatial blocks to infer (default: 10). Use --full for entire grid.",
    )
    p.add_argument(
        "--full",
        action="store_true",
        help="Infer entire coarse grid (ignore --limit).",
    )
    p.add_argument(
        "--skip-write",
        action="store_true",
        help="Run inference only; save prediction to --numpy-out",
    )
    p.add_argument(
        "--numpy-out",
        type=Path,
        default=None,
        help="Optional .npy path when using --skip-write",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="DEBUG logging",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    load_dotenv(NOTEBOOKS_DIR / ".env", override=True)

    artifact_path = args.artifact.expanduser().resolve()
    if args.block_workers > 1:
        artifact_gib = artifact_path.stat().st_size / (1024**3)
        log.warning(
            "block-workers=%s: each process loads the RF (~%.0f GiB RAM each for "
            "a %.1f GiB artifact). Prefer --block-workers 1 unless you have "
            "enough memory.",
            args.block_workers,
            artifact_gib * 4,
            artifact_gib,
        )

    bundle = load_patch_classifier_artifact(artifact_path)
    log.info(
        "Loaded classifier patch_size=%s n_channels=%s",
        bundle.patch_size,
        bundle.n_channels,
    )

    configure_orto_reader(args.orto_store, time_index=args.orto_time_index)
    cob_ds = load_cube(args.cobertes_store)
    coarse_shape = (
        int(cob_ds["data"].sizes["y"]),
        int(cob_ds["data"].sizes["x"]),
    )
    log.info("Coarse grid %s × %s", coarse_shape[0], coarse_shape[1])

    max_blocks = None if args.full else args.limit
    if max_blocks is not None:
        n_blocks = len(
            iter_coarse_blocks(coarse_shape[0], coarse_shape[1], args.block_size)
        )
        log.info(
            "Smoke test: inferring at most %s of %s blocks (pass --full for all)",
            max_blocks,
            n_blocks,
        )

    use_process_pool = args.block_workers > 1
    pred = predict_patch_features_on_grid(
        None,
        None,
        coarse_shape,
        estimator=None if use_process_pool else bundle.estimator,
        estimator_path=str(artifact_path) if use_process_pool else None,
        read_block_factory=orto_read_block_factory,
        scale=args.fine_per_coarse,
        patch_size=bundle.patch_size,
        n_channels=bundle.n_channels,
        block_size=args.block_size,
        group_tile=args.group_tile,
        block_workers=args.block_workers,
        max_workers=args.slab_workers,
        out_dtype=np.uint8,
        progress=True,
        max_blocks=max_blocks,
    )
    log.info(
        "Inference done shape=%s dtype=%s unique=%s",
        pred.shape,
        pred.dtype,
        len(np.unique(pred)),
    )

    if args.skip_write:
        out_npy = args.numpy_out or NOTEBOOKS_DIR / "artifacts/rf_pred_2025.npy"
        out_npy.parent.mkdir(parents=True, exist_ok=True)
        np.save(out_npy, pred)
        log.info("Wrote %s", out_npy.resolve())
        return 0

    out_ds = single_time_raster_dataset(
        cob_ds,
        pred,
        np.datetime64(args.inference_time),
        derived_note=(
            "RF orto patch 4×4 @ 0.25 m; "
            "train labels cobertes 2024; inference orto 2025"
        ),
    )
    out_store = args.out_store.expanduser().resolve()
    out_store.parent.mkdir(parents=True, exist_ok=True)
    out_path = write_base_cube(
        out_ds,
        out_store,
        encoding_template=cob_ds,
    )
    log.info("Wrote delivered Zarr → %s", out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())