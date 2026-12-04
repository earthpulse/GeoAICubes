#!/usr/bin/env python3
"""Demo UNet full-grid inference and Zarr export (suitable for ``tsp``)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import numpy as np
import torch
import xarray as xr
from dotenv import load_dotenv
from tqdm.auto import tqdm

NOTEBOOKS_DIR = Path(__file__).resolve().parent
ARTIFACTS_DIR = NOTEBOOKS_DIR / "artifacts"
if str(NOTEBOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(NOTEBOOKS_DIR))

from geoaicubes import load_cube
from geoaicubes.io.cube_write import (
    single_time_raster_dataset,
    write_base_cube,
)
from src.module import SegmentationModule

log = logging.getLogger(__name__)


def resolve_checkpoint(path: Path | None) -> Path:
    if path is not None:
        p = path.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"checkpoint not found: {p}")
        return p
    candidates = sorted(
        (NOTEBOOKS_DIR / "checkpoints").glob("*.ckpt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        msg = (
            "no --checkpoint and no *.ckpt under notebooks/checkpoints; "
            "train with train.py first"
        )
        raise FileNotFoundError(msg)
    return candidates[0]


def orto_patch_tensor(
    orto_da: xr.DataArray,
    y0: int,
    x0: int,
    *,
    label_ps: int,
    input_scale: int,
    grid_h: int,
    grid_w: int,
) -> tuple[torch.Tensor, int, int]:
    """Padded orto chip ``(C, label_ps×scale, label_ps×scale)`` and valid coarse span."""
    image_ps = label_ps * input_scale
    y1 = min(y0 + label_ps, grid_h)
    x1 = min(x0 + label_ps, grid_w)
    ch, cw = y1 - y0, x1 - x0
    fy0, fx0 = y0 * input_scale, x0 * input_scale
    img = orto_da.isel(
        y=slice(fy0, fy0 + ch * input_scale),
        x=slice(fx0, fx0 + cw * input_scale),
    ).values
    if img.ndim == 2:
        img = img[np.newaxis, ...]
    img = np.asarray(img, dtype=np.float32) / 255.0
    n_bands = img.shape[0]
    padded = np.zeros((n_bands, image_ps, image_ps), dtype=np.float32)
    padded[:, : img.shape[1], : img.shape[2]] = img
    return torch.from_numpy(padded), ch, cw


def iter_coarse_tiles(
    grid_h: int,
    grid_w: int,
    tile: int,
) -> list[tuple[int, int]]:
    return [
        (y0, x0)
        for y0 in range(0, grid_h, tile)
        for x0 in range(0, grid_w, tile)
    ]


@torch.inference_mode()
def predict_unet_on_grid(
    module: SegmentationModule,
    orto_da: xr.DataArray,
    *,
    grid_h: int,
    grid_w: int,
    label_patch_size: int,
    input_scale: int,
    batch_size: int,
    device: torch.device,
    max_batches: int | None = None,
) -> np.ndarray:
    module.eval()
    out = np.zeros((grid_h, grid_w), dtype=np.uint8)
    tiles = iter_coarse_tiles(grid_h, grid_w, label_patch_size)
    batch_starts = list(range(0, len(tiles), batch_size))
    if max_batches is not None:
        batch_starts = batch_starts[:max_batches]
    for i in tqdm(batch_starts, desc="UNet tiles", unit="batch"):
        batch_tiles = tiles[i : i + batch_size]
        imgs: list[torch.Tensor] = []
        meta: list[tuple[int, int, int, int]] = []
        for y0, x0 in batch_tiles:
            tensor, ch, cw = orto_patch_tensor(
                orto_da,
                y0,
                x0,
                label_ps=label_patch_size,
                input_scale=input_scale,
                grid_h=grid_h,
                grid_w=grid_w,
            )
            imgs.append(tensor)
            meta.append((y0, x0, ch, cw))
        batch = torch.stack(imgs, dim=0).to(device)
        logits = module(batch)
        preds = logits.argmax(dim=1).cpu().numpy()
        for j, (y0, x0, ch, cw) in enumerate(meta):
            out[y0 : y0 + ch, x0 : x0 + cw] = preds[j, :ch, :cw].astype(np.uint8)
    return out


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--checkpoint",
        type=Path,
        default=None,
        help="Lightning checkpoint (default: newest under notebooks/checkpoints/)",
    )
    p.add_argument(
        "--cobertes-store",
        default="GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
        help="Template cube for grid shape and metadata",
    )
    p.add_argument(
        "--orto-store",
        default="Geodatacube_orto_2024_2025.zarr",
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
        default=ARTIFACTS_DIR / "GeoDataCube_cobertes-unet-orto-2025.zarr",
        help="Output Zarr path (default: notebooks/artifacts/...)",
    )
    p.add_argument("--label-patch-size", type=int, default=64)
    p.add_argument("--input-scale", type=int, default=4)
    p.add_argument("--batch-size", type=int, default=4)
    p.add_argument(
        "--device",
        default="auto",
        choices=("auto", "cpu", "cuda", "mps"),
    )
    p.add_argument(
        "--inference-time",
        default="2025-01-01T00:00:00",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=10,
        metavar="N",
        help="Max tile batches to infer (default: 10). Use --full for entire grid.",
    )
    p.add_argument(
        "--full",
        action="store_true",
        help="Infer entire coarse grid (ignore --limit).",
    )
    p.add_argument("--skip-write", action="store_true")
    p.add_argument("--numpy-out", type=Path, default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args()


def resolve_device(name: str) -> torch.device:
    if name == "auto":
        if torch.cuda.is_available():
            return torch.device("cuda")
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return torch.device("mps")
        return torch.device("cpu")
    return torch.device(name)


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    load_dotenv(NOTEBOOKS_DIR / ".env", override=True)

    ckpt = resolve_checkpoint(args.checkpoint)
    device = resolve_device(args.device)
    log.info("Checkpoint %s | device %s", ckpt, device)

    module = SegmentationModule.load_from_checkpoint(
        str(ckpt),
        map_location=device,
    )
    module.to(device)

    cob_ds = load_cube(args.cobertes_store)
    orto_da = load_cube(args.orto_store, chunks={})["data"].isel(
        time=args.orto_time_index
    )
    grid_h = int(cob_ds["data"].sizes["y"])
    grid_w = int(cob_ds["data"].sizes["x"])
    log.info("Coarse grid %s × %s", grid_h, grid_w)

    max_batches = None if args.full else args.limit
    if max_batches is not None:
        n_tiles = len(iter_coarse_tiles(grid_h, grid_w, args.label_patch_size))
        n_batches = (n_tiles + args.batch_size - 1) // args.batch_size
        log.info(
            "Smoke test: inferring at most %s of %s batches (%s tiles; --full for all)",
            max_batches,
            n_batches,
            n_tiles,
        )

    if "bands" in orto_da.sizes:
        n_bands = int(orto_da.sizes["bands"])
    elif "band" in orto_da.sizes:
        n_bands = int(orto_da.sizes["band"])
    else:
        n_bands = 1
    if module.hparams.in_channels != n_bands:
        log.warning(
            "orto bands=%s but model in_channels=%s",
            n_bands,
            module.hparams.in_channels,
        )

    pred = predict_unet_on_grid(
        module,
        orto_da,
        grid_h=grid_h,
        grid_w=grid_w,
        label_patch_size=args.label_patch_size,
        input_scale=args.input_scale,
        batch_size=args.batch_size,
        device=device,
        max_batches=max_batches,
    )
    log.info(
        "Inference done shape=%s unique=%s",
        pred.shape,
        len(np.unique(pred)),
    )

    if args.skip_write:
        out_npy = args.numpy_out or NOTEBOOKS_DIR / "artifacts/unet_pred_2025.npy"
        out_npy.parent.mkdir(parents=True, exist_ok=True)
        np.save(out_npy, pred)
        log.info("Wrote %s", out_npy.resolve())
        return 0

    out_ds = single_time_raster_dataset(
        cob_ds,
        pred,
        np.datetime64(args.inference_time),
        derived_note=(
            f"UNet {module.hparams.model_name}/{module.hparams.encoder_name}; "
            f"orto {args.orto_time_index} @ {args.input_scale}×; checkpoint {ckpt.name}"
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