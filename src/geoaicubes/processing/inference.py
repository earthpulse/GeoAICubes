"""Batched inference on a coarse index grid using fine-scale patch features."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from io import BytesIO

import joblib
import numpy as np
from tqdm.auto import tqdm

from geoaicubes.processing.labels import ClassPixelSamples
from geoaicubes.processing.patches import BlockReader3D, extract_patch_features

PredictFn = Callable[[np.ndarray], np.ndarray]
ReadBlockFactory = Callable[[], BlockReader3D]

_BLOCK_ESTIMATOR: Any = None
_BLOCK_READ_BLOCK: BlockReader3D | None = None


@dataclass(frozen=True)
class _SpatialBlockJob:
    y0: int
    y1: int
    x0: int
    x1: int
    scale: int
    patch_size: int
    n_channels: int
    group_tile: int
    slab_workers: int
    out_dtype: str | None


def iter_coarse_blocks(
    height: int,
    width: int,
    block: int,
) -> list[tuple[int, int, int, int]]:
    """``(y0, y1, x0, x1)`` tiles covering a ``height × width`` index grid."""
    spans: list[tuple[int, int, int, int]] = []
    for y0 in range(0, height, block):
        y1 = min(y0 + block, height)
        for x0 in range(0, width, block):
            x1 = min(x0 + block, width)
            spans.append((y0, y1, x0, x1))
    return spans


def _resolve_slab_workers(
    block_workers: int,
    max_workers: int | None,
) -> int:
    cpus = os.cpu_count() or 1
    if max_workers is not None:
        return max(1, max_workers)
    if block_workers <= 1:
        return cpus
    return max(1, cpus // block_workers)


def _load_estimator_from_joblib_path(path: str) -> Any:
    raw = joblib.load(path, mmap_mode="r")
    if isinstance(raw, dict) and "model" in raw:
        return raw["model"]
    return raw


def _init_block_worker(
    estimator_bytes: bytes | None,
    read_block_factory: ReadBlockFactory,
    estimator_path: str | None = None,
) -> None:
    global _BLOCK_ESTIMATOR, _BLOCK_READ_BLOCK
    if estimator_path:
        _BLOCK_ESTIMATOR = _load_estimator_from_joblib_path(estimator_path)
    elif estimator_bytes is not None:
        _BLOCK_ESTIMATOR = joblib.load(BytesIO(estimator_bytes))
    else:
        msg = "estimator_bytes or estimator_path required for process pool workers"
        raise RuntimeError(msg)
    _BLOCK_READ_BLOCK = read_block_factory()


def _process_pool_block(
    job: _SpatialBlockJob,
) -> tuple[int, int, int, int, np.ndarray]:
    if _BLOCK_READ_BLOCK is None or _BLOCK_ESTIMATOR is None:
        msg = "process pool worker not initialized"
        raise RuntimeError(msg)
    out_dtype = np.dtype(job.out_dtype) if job.out_dtype else None
    return _predict_spatial_block(
        job.y0,
        job.y1,
        job.x0,
        job.x1,
        _BLOCK_READ_BLOCK,
        sklearn_predict_fn(_BLOCK_ESTIMATOR),
        scale=job.scale,
        patch_size=job.patch_size,
        n_channels=job.n_channels,
        group_tile=job.group_tile,
        slab_workers=job.slab_workers,
        out_dtype=out_dtype,
    )


def _predict_spatial_block(
    y0: int,
    y1: int,
    x0: int,
    x1: int,
    read_block: BlockReader3D,
    predict_fn: PredictFn,
    *,
    scale: int,
    patch_size: int,
    n_channels: int,
    group_tile: int,
    slab_workers: int,
    out_dtype: np.dtype | None,
) -> tuple[int, int, int, int, np.ndarray]:
    yy, xx = np.meshgrid(
        np.arange(y0, y1, dtype=np.int32),
        np.arange(x0, x1, dtype=np.int32),
        indexing="ij",
    )
    n_pix = (y1 - y0) * (x1 - x0)
    samples = ClassPixelSamples(
        y=yy.ravel(),
        x=xx.ravel(),
        label=np.zeros(n_pix, dtype=np.uint8),
    )
    feat = extract_patch_features(
        read_block,
        samples,
        scale=scale,
        patch_size=patch_size,
        n_channels=n_channels,
        group_tile=group_tile,
        max_workers=slab_workers,
        progress=False,
    )
    pred = np.asarray(predict_fn(feat))
    if pred.ndim != 1:
        msg = f"predict_fn must return (n_samples,), got shape {pred.shape}"
        raise ValueError(msg)
    if out_dtype is not None:
        pred = pred.astype(out_dtype, copy=False)
    block = pred.reshape(y1 - y0, x1 - x0)
    return y0, y1, x0, x1, block


def sklearn_predict_fn(estimator: Any) -> PredictFn:
    """Wrap an object with ``predict(X)`` for :func:`predict_patch_features_on_grid`."""

    def predict(features: np.ndarray) -> np.ndarray:
        return np.asarray(estimator.predict(features))

    return predict


def predict_patch_features_on_grid(
    predict_fn: PredictFn | None,
    read_block: BlockReader3D | None,
    shape: tuple[int, int],
    *,
    scale: int,
    patch_size: int,
    n_channels: int,
    estimator: Any | None = None,
    estimator_path: str | os.PathLike[str] | None = None,
    read_block_factory: ReadBlockFactory | None = None,
    block_size: int = 512,
    group_tile: int = 128,
    max_workers: int | None = None,
    block_workers: int = 1,
    progress: bool = True,
    progress_desc: str = "patch inference",
    out_dtype: np.dtype | None = None,
    max_blocks: int | None = None,
) -> np.ndarray:
    """Run *predict_fn* on patch features for every index on a coarse grid.

    Each coarse ``(y, x)`` uses the same feature layout as
    :func:`~geoaicubes.processing.patches.extract_patch_features` (fine
    ``read_block`` anchored with *scale* and *patch_size*).

    Parameters
    ----------
    predict_fn, read_block
        Used when ``block_workers == 1``. Either *predict_fn* or *estimator*
        must be set.
    estimator, estimator_path, read_block_factory
        Required when ``block_workers > 1`` (process pool). Prefer
        *estimator_path* for large joblib bundles (mmap per worker). Each worker
        calls *read_block_factory* once at startup for its own reader.
    max_workers
        Thread pool size for **slab** reads inside each block. When
        *block_workers* > 1 and this is omitted, defaults to
        ``cpus // block_workers``.
    block_workers
        Spatial blocks run in a :class:`ProcessPoolExecutor` when > 1.
    max_blocks
        When set, only the first *max_blocks* spatial tiles are inferred; the
        rest of the output grid stays zero-filled (smoke tests).
    """
    if block_workers < 1:
        raise ValueError("block_workers must be >= 1")
    if max_blocks is not None and max_blocks < 1:
        raise ValueError("max_blocks must be >= 1 when set")

    height, width = shape
    blocks = iter_coarse_blocks(height, width, block_size)
    if max_blocks is not None:
        blocks = blocks[:max_blocks]
    slab_workers = _resolve_slab_workers(block_workers, max_workers)
    dtype_name = np.dtype(out_dtype).name if out_dtype is not None else None

    out: np.ndarray | None = None

    def _apply_block(y0: int, y1: int, x0: int, x1: int, block: np.ndarray) -> None:
        nonlocal out
        if out is None:
            dtype = out_dtype if out_dtype is not None else block.dtype
            out = np.zeros((height, width), dtype=dtype)
        out[y0:y1, x0:x1] = block

    if block_workers <= 1:
        if read_block is None:
            if read_block_factory is None:
                msg = "read_block or read_block_factory required"
                raise ValueError(msg)
            read_block = read_block_factory()
        fn = predict_fn
        if fn is None:
            if estimator is None:
                msg = "predict_fn or estimator required"
                raise ValueError(msg)
            fn = sklearn_predict_fn(estimator)

        block_iter: Iterable[tuple[int, int, int, int]] = blocks
        if progress:
            block_iter = tqdm(blocks, desc=progress_desc, unit="block")
        for y0, y1, x0, x1 in block_iter:
            *_, block = _predict_spatial_block(
                y0,
                y1,
                x0,
                x1,
                read_block,
                fn,
                scale=scale,
                patch_size=patch_size,
                n_channels=n_channels,
                group_tile=group_tile,
                slab_workers=slab_workers,
                out_dtype=out_dtype,
            )
            _apply_block(y0, y1, x0, x1, block)
    else:
        if read_block_factory is None:
            msg = "block_workers > 1 requires read_block_factory"
            raise ValueError(msg)
        if estimator_path is None and estimator is None:
            msg = "block_workers > 1 requires estimator or estimator_path"
            raise ValueError(msg)
        estimator_bytes: bytes | None = None
        init_path: str | None = None
        if estimator_path is not None:
            init_path = str(estimator_path)
        else:
            buf = BytesIO()
            joblib.dump(estimator, buf)
            estimator_bytes = buf.getvalue()
        jobs = [
            _SpatialBlockJob(
                y0,
                y1,
                x0,
                x1,
                scale,
                patch_size,
                n_channels,
                group_tile,
                slab_workers,
                dtype_name,
            )
            for y0, y1, x0, x1 in blocks
        ]
        with ProcessPoolExecutor(
            max_workers=block_workers,
            initializer=_init_block_worker,
            initargs=(estimator_bytes, read_block_factory, init_path),
        ) as pool:
            futures = [pool.submit(_process_pool_block, job) for job in jobs]
            completed = as_completed(futures)
            if progress:
                completed = tqdm(
                    completed,
                    total=len(futures),
                    desc=progress_desc,
                    unit="block",
                )
            for fut in completed:
                y0, y1, x0, x1, block = fut.result()
                _apply_block(y0, y1, x0, x1, block)

    assert out is not None
    return out


__all__ = [
    "PredictFn",
    "ReadBlockFactory",
    "iter_coarse_blocks",
    "predict_patch_features_on_grid",
    "sklearn_predict_fn",
]