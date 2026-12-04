from __future__ import annotations

import lightning as L
import numpy as np
import torch
import xarray as xr
from collections.abc import Mapping, Sequence
from torch.utils.data import DataLoader, Dataset
import albumentations as A

from geoaicubes import load_cube

from src.utils import (
    IndexRect,
    ValBox,
    grid_patch_origins,
    has_train_origins,
    index_rects_from_val_boxes,
    patch_intersects_any_rect,
)

COBERTES_STORE = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr"
ORTO_STORE = "Geodatacube_orto_2024_2025.zarr"


def _maybe_time(da: xr.DataArray, time_index: int | None) -> xr.DataArray:
    if "time" not in da.dims:
        return da
    idx = -1 if time_index is None else time_index
    return da.isel(time=idx)


def _load_cobertes_orto_arrays(
    cobertes_store: str,
    orto_store: str,
    *,
    label_patch_size: int,
    input_scale: int,
    cob_time: int | None = -1,
    orto_time: int = 0,
    variable: str = "data",
) -> tuple[xr.DataArray, xr.DataArray, int, int]:
    cob_ds = load_cube(cobertes_store)
    orto_ds = load_cube(orto_store)
    cob_da = _maybe_time(cob_ds[variable], cob_time)
    orto_da = _maybe_time(orto_ds[variable], orto_time)
    h = int(cob_da.sizes["y"])
    w = int(cob_da.sizes["x"])
    if h < label_patch_size or w < label_patch_size:
        raise ValueError(f"coarse grid {h}x{w} < patch {label_patch_size}")
    return cob_da, orto_da, h, w


def _patch_tensors(
    cob_da: xr.DataArray,
    orto_da: xr.DataArray,
    y0: int,
    x0: int,
    *,
    label_ps: int,
    image_ps: int,
    input_scale: int,
    trans: A.Compose | None = None,
) -> tuple[torch.Tensor, torch.Tensor]:
    mask = cob_da.isel(
        y=slice(y0, y0 + label_ps),
        x=slice(x0, x0 + label_ps),
    ).values

    fy0, fx0 = y0 * input_scale, x0 * input_scale
    img = orto_da.isel(
        y=slice(fy0, fy0 + image_ps),
        x=slice(fx0, fx0 + image_ps),
    ).values

    if trans is not None:
        trans_out = trans(image=img.transpose(1, 2, 0), mask=mask)
        img = trans_out["image"].transpose(2, 0, 1)
        mask = trans_out["mask"]

    img_t = torch.from_numpy(np.asarray(img, dtype=np.float32) / 255.0)
    mask_t = torch.from_numpy(np.asarray(mask, dtype=np.int64))
    return img_t, mask_t


class CobertesOrtoPatchDataset(Dataset):
    """Random coarse patches; ``__len__`` is patches drawn per epoch (not grid size)."""

    def __init__(
        self,
        cobertes_store: str = COBERTES_STORE,
        orto_store: str = ORTO_STORE,
        *,
        label_patch_size: int = 64,
        input_scale: int = 4,
        samples_per_epoch: int,
        cob_time: int | None = -1,
        orto_time: int = 0,
        variable: str = "data",
        seed: int | None = None,
        deterministic: bool = False,
        trans: A.Compose | None = None,
        exclude_val_boxes: Sequence[ValBox | Mapping[str, float]] | None = None,
    ):
        if samples_per_epoch < 1:
            raise ValueError("samples_per_epoch must be >= 1")

        self.label_ps = label_patch_size
        self.input_scale = input_scale
        self.image_ps = label_patch_size * input_scale
        self.samples_per_epoch = samples_per_epoch
        self.deterministic = deterministic

        self.cob_da, self.orto_da, self.h, self.w = _load_cobertes_orto_arrays(
            cobertes_store,
            orto_store,
            label_patch_size=label_patch_size,
            input_scale=input_scale,
            cob_time=cob_time,
            orto_time=orto_time,
            variable=variable,
        )

        self._val_rects: list[IndexRect] = []
        if exclude_val_boxes:
            self._val_rects = index_rects_from_val_boxes(self.cob_da, exclude_val_boxes)
            if not self._val_rects:
                raise ValueError("exclude_val_boxes did not overlap the coarse grid")
            if not has_train_origins(self.h, self.w, self.label_ps, self._val_rects):
                raise ValueError("no training patches remain outside val_boxes")

        self._seed = seed
        self.rng = np.random.default_rng(seed)
        self.trans = trans

    def reset_rng(self) -> None:
        """Restore patch RNG (e.g. so overfit epochs replay the same first batch)."""
        self.rng = np.random.default_rng(self._seed)

    def __len__(self) -> int:
        return self.samples_per_epoch

    def _random_origin(self, idx: int) -> tuple[int, int]:
        max_y = self.h - self.label_ps
        max_x = self.w - self.label_ps
        if max_y < 0 or max_x < 0:
            raise ValueError("patch size exceeds grid")

        if not self._val_rects:
            if self.deterministic:
                rng = np.random.default_rng(idx)
            else:
                rng = self.rng
            y0 = int(rng.integers(0, max_y + 1))
            x0 = int(rng.integers(0, max_x + 1))
            return y0, x0

        for attempt in range(10_000):
            if self.deterministic:
                rng = np.random.default_rng((idx, attempt))
            else:
                rng = self.rng
            y0 = int(rng.integers(0, max_y + 1))
            x0 = int(rng.integers(0, max_x + 1))
            if not patch_intersects_any_rect(y0, x0, self.label_ps, self._val_rects):
                return y0, x0
        raise RuntimeError("failed to sample a training patch outside val_boxes")

    def __getitem__(self, idx: int) -> tuple[torch.Tensor, torch.Tensor]:
        y0, x0 = self._random_origin(idx)
        return _patch_tensors(
            self.cob_da,
            self.orto_da,
            y0,
            x0,
            label_ps=self.label_ps,
            image_ps=self.image_ps,
            input_scale=self.input_scale,
            trans=self.trans,
        )


class CobertesOrtoGridDataset(Dataset):
    """Non-overlapping ``label_patch_size`` tiles; optionally filtered by val boxes."""

    def __init__(
        self,
        cobertes_store: str = COBERTES_STORE,
        orto_store: str = ORTO_STORE,
        *,
        label_patch_size: int = 64,
        input_scale: int = 4,
        cob_time: int | None = -1,
        orto_time: int = 0,
        variable: str = "data",
        trans: A.Compose | None = None,
        val_boxes: Sequence[ValBox | Mapping[str, float]] | None = None,
    ):
        self.label_ps = label_patch_size
        self.input_scale = input_scale
        self.image_ps = label_patch_size * input_scale

        self.cob_da, self.orto_da, self.h, self.w = _load_cobertes_orto_arrays(
            cobertes_store,
            orto_store,
            label_patch_size=label_patch_size,
            input_scale=input_scale,
            cob_time=cob_time,
            orto_time=orto_time,
            variable=variable,
        )

        self.ny = self.h // self.label_ps
        self.nx = self.w // self.label_ps
        if self.ny < 1 or self.nx < 1:
            raise ValueError(
                f"grid {self.h}x{self.w} yields no full {self.label_ps}px tiles"
            )

        if val_boxes:
            rects = index_rects_from_val_boxes(self.cob_da, val_boxes)
            if not rects:
                raise ValueError("val_boxes did not overlap the coarse grid")
            self._origins = grid_patch_origins(
                self.h, self.w, self.label_ps, rects, inside=True
            )
            if not self._origins:
                raise ValueError("no validation tiles intersect val_boxes")
        else:
            self._origins = [
                (row * self.label_ps, col * self.label_ps)
                for row in range(self.ny)
                for col in range(self.nx)
            ]

        self.trans = trans

    def __len__(self) -> int:
        return len(self._origins)

    def patch_origin(self, idx: int) -> tuple[int, int]:
        if idx < 0 or idx >= len(self):
            raise IndexError(idx)
        return self._origins[idx]

    def __getitem__(self, idx: int) -> tuple[torch.Tensor, torch.Tensor]:
        y0, x0 = self.patch_origin(idx)
        return _patch_tensors(
            self.cob_da,
            self.orto_da,
            y0,
            x0,
            label_ps=self.label_ps,
            image_ps=self.image_ps,
            input_scale=self.input_scale,
            trans=self.trans,
        )


class GeoAICubesDataModule(L.LightningDataModule):
    """Patch loader for cobertes + orto.

    Training: ``samples_per_epoch`` counts **batches** per epoch
    (each epoch runs that many ``DataLoader`` steps at ``batch_size``).
    Patches are sampled outside ``val_boxes`` when that list is set.

    Validation: non-overlapping grid tiles intersecting ``val_boxes`` (EPSG:25831
    keys ``xmin``, ``xmax``, ``ymin``, ``ymax`` on the cube x/y coordinates).
    """

    def __init__(
        self,
        cobertes_store: str = COBERTES_STORE,
        orto_store: str = ORTO_STORE,
        *,
        batch_size: int,
        samples_per_epoch: int,
        val_boxes: Sequence[ValBox | Mapping[str, float]],
        num_workers: int = 0,
        label_patch_size: int = 64,
        input_scale: int = 4,
        seed: int = 42,
        trans: A.Compose | None = None,
        pin_memory: bool = False,
        deterministic: bool = False,
    ):
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if samples_per_epoch < 1:
            raise ValueError("samples_per_epoch (batches) must be >= 1")

        super().__init__()
        self.save_hyperparameters()
        self.cobertes_store = cobertes_store
        self.orto_store = orto_store
        self.val_boxes = list(val_boxes) if val_boxes else None
        self.trans = trans
        self.num_workers = num_workers
        self.pin_memory = pin_memory
        self.deterministic = deterministic

    def setup(self, stage: str | None = None) -> None:
        bs = self.hparams.batch_size
        train_patches = self.hparams.samples_per_epoch * bs
        val_boxes = self.val_boxes

        kw = dict(
            cobertes_store=self.cobertes_store,
            orto_store=self.orto_store,
            label_patch_size=self.hparams.label_patch_size,
            input_scale=self.hparams.input_scale,
        )
        self.train_ds = CobertesOrtoPatchDataset(
            **kw,
            samples_per_epoch=train_patches,
            seed=self.hparams.seed,
            deterministic=self.deterministic,
            trans=self.trans,
            exclude_val_boxes=val_boxes,
        )
        self.val_ds = CobertesOrtoGridDataset(**kw, val_boxes=val_boxes)

    def train_dataloader(self, shuffle: bool = True) -> DataLoader:
        return DataLoader(
            self.train_ds,
            batch_size=self.hparams.batch_size,
            shuffle=shuffle,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
        )

    def val_dataloader(self) -> DataLoader:
        return DataLoader(
            self.val_ds,
            batch_size=self.hparams.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
        )