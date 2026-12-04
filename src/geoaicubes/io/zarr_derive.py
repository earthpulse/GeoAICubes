"""Derive new Zarr v3 stores from existing datasets (merge, relabel, metadata)."""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import warnings
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr
import zarr

logger = logging.getLogger(__name__)

TimeLabel = np.datetime64 | str

TransformFn = Callable[[xr.Dataset], xr.Dataset]


def open_zarr_lazy(path: Path | str) -> xr.Dataset:
    """Open Zarr with Dask chunking for lazy derive/merge (no full-raster load)."""
    path = Path(path)
    try:
        import dask.array  # noqa: F401
    except ImportError:
        return xr.open_zarr(path)
    return xr.open_zarr(path, chunks="auto")


_DEFAULT_CLASS_PALETTE_RGBA: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 0, 0),
    (128, 128, 128, 255),
    (220, 20, 60, 255),
    (255, 69, 0, 255),
    (210, 105, 30, 255),
    (255, 215, 0, 255),
    (255, 250, 205, 255),
    (255, 255, 0, 255),
    (255, 165, 0, 255),
    (173, 255, 47, 255),
    (154, 205, 50, 255),
    (34, 139, 34, 255),
    (0, 100, 0, 255),
    (107, 142, 35, 255),
    (189, 183, 107, 255),
    (0, 139, 139, 255),
    (0, 0, 255, 255),
)


_ZARR_VAR_ENCODING_KEYS = frozenset(
    {
        "chunks",
        "shards",
        "compressors",
        "filters",
        "serializer",
        "cache_metadata",
        "write_empty_chunks",
        "chunk_key_encoding",
        "fill_value",
    }
)


def encoding_subset(encoding: dict[str, Any]) -> dict[str, Any]:
    """Keep only keys accepted by xarray's Zarr v3 writer."""
    return {k: v for k, v in encoding.items() if k in _ZARR_VAR_ENCODING_KEYS}


def encoding_from_template(
    template: xr.Dataset,
    target: xr.Dataset,
    *,
    data_var: str = "data",
    data_chunks: tuple[int, ...] | None = None,
    data_shards: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Copy Zarr encodings from *template* where variable names match *target*."""
    out: dict[str, Any] = {}
    for name in target.variables:
        if name not in template:
            continue
        block = encoding_subset(dict(template[name].encoding))
        if name == data_var:
            if data_chunks is not None:
                block["chunks"] = data_chunks
            if data_shards is not None:
                block["shards"] = data_shards
        out[name] = block
    return out


def consolidate_zarr_metadata(store: Path | str) -> None:
    """Refresh inline consolidated metadata from on-disk array metadata (Zarr v3).

    Needed after low-level ``resize`` / shard copies that change shapes without
    rewriting the root ``zarr.json`` consolidated block (resilient time merges).
    """
    path = Path(store).resolve()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Consolidated metadata is currently not part",
            category=UserWarning,
        )
        zarr.consolidate_metadata(str(path))


def write_zarr_v3(
    ds: xr.Dataset,
    path: Path | str,
    encoding: dict[str, Any],
    *,
    overwrite: bool = True,
    consolidated: bool = True,
    align_chunks: bool = False,
) -> Path:
    """Write *ds* as Zarr v3 with explicit chunk encoding."""
    path = Path(path).resolve()
    if overwrite and path.exists():
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=consolidated,
        encoding=encoding,
        align_chunks=align_chunks,
    )
    return path


def _chunk_dataset_from_encoding(
    ds: xr.Dataset,
    dim_order: tuple[str, ...] | None,
    data_chunks: tuple[int, ...] | None,
    *,
    data_var: str = "data",
) -> xr.Dataset:
    if not data_chunks:
        return ds
    names = dim_order or tuple(ds[data_var].dims)
    if len(data_chunks) != len(names):
        return ds
    return ds.chunk({name: size for name, size in zip(names, data_chunks, strict=True)})


def _default_fill_value(dtype: np.dtype) -> int | float:
    if dtype.kind in "iu":
        return 0
    if dtype.kind == "f":
        return float("nan")
    return 0


def _resize_time_coordinate(store: Path, time_labels: Sequence[TimeLabel]) -> None:
    time_path = store / "time"
    if not time_path.is_dir():
        return
    tarr = zarr.open_array(time_path, mode="r+")
    labels = [np.datetime64(t) for t in time_labels]
    tarr.resize((len(labels),))
    base = labels[0]
    if np.issubdtype(tarr.dtype, np.datetime64):
        tarr[...] = np.asarray(labels, dtype=tarr.dtype)
        return
    day_offsets = [
        (label - base) / np.timedelta64(1, "D")
        for label in labels  # type: ignore[operator]
    ]
    tarr[...] = np.asarray(day_offsets, dtype=tarr.dtype)


def _copy_time_slice_shards(
    source_store: Path,
    dest_arr: zarr.Array,
    time_index: int,
    *,
    fill_value: int | float,
    damaged_log: list[dict[str, Any]],
) -> None:
    """Copy one 3-D source ``data`` array into ``dest_arr`` at *time_index*."""
    src_arr = zarr.open_array(source_store / "data", mode="r")
    for region in src_arr._iter_chunk_regions():
        dest_region = (slice(time_index, time_index + 1), *region)
        try:
            block = np.asarray(src_arr[region])
            dest_arr[dest_region] = block[np.newaxis, ...]
        except Exception as exc:
            region_str = tuple(
                (s.start, s.stop) for s in region if isinstance(s, slice)
            )
            logger.warning(
                "Damaged shard in %s (time=%s, region=%s): %s",
                source_store.name,
                time_index,
                region_str,
                exc,
            )
            damaged_log.append(
                {
                    "source": source_store.name,
                    "time_index": time_index,
                    "region": region_str,
                    "error": str(exc),
                }
            )
            shard_shape = (1, *tuple(s.stop - s.start for s in region))
            dest_arr[dest_region] = np.full(
                shard_shape, fill_value, dtype=dest_arr.dtype
            )


def assign_band_labels(
    ds: xr.Dataset,
    labels: Sequence[str],
    *,
    dim: str = "bands",
    string_width: int | None = None,
    drop_existing_coord_var: bool = True,
) -> xr.Dataset:
    """Set band-dimension coordinate labels in place (no ``isel`` / resampling)."""
    if dim not in ds.dims:
        raise ValueError(f"Dataset has no dimension {dim!r}")
    n = int(ds.sizes[dim])
    label_list = [str(x) for x in labels]
    if n != len(label_list):
        raise ValueError(f"Expected {len(label_list)} labels for {dim}={n}")
    current = [str(v) for v in ds.coords[dim].values] if dim in ds.coords else []
    if current == label_list:
        return ds
    if drop_existing_coord_var:
        ds = ds.drop_vars(dim, errors="ignore")
    width = string_width
    if width is None:
        width = max(len(s) for s in label_list)
    dtype = np.dtype(f"U{width}")
    return ds.assign_coords({dim: (dim, np.array(label_list, dtype=dtype))})


def rename_band_dim(
    ds: xr.Dataset,
    *,
    from_dim: str,
    to_dim: str,
) -> xr.Dataset:
    """Rename the band dimension (e.g. ``band`` → ``bands``)."""
    if from_dim not in ds.dims:
        raise ValueError(f"Missing dimension {from_dim!r}")
    return ds.rename({from_dim: to_dim})


def relabel_band_dimension(
    ds: xr.Dataset,
    labels: Sequence[str],
    *,
    from_dim: str = "band",
    to_dim: str = "bands",
    dim_order: tuple[str, ...] | None = None,
    string_width: int | None = None,
) -> xr.Dataset:
    """Rename band dim (optional), assign string labels, optional ``transpose``."""
    dim = to_dim if to_dim in ds.dims else from_dim
    if from_dim in ds.dims and from_dim != to_dim:
        ds = rename_band_dim(ds, from_dim=from_dim, to_dim=to_dim)
        dim = to_dim
    ds = assign_band_labels(ds, labels, dim=dim, string_width=string_width)
    if dim_order:
        ds = ds.transpose(*dim_order, missing_dims="ignore")
    return ds


def merge_on_time(
    datasets: Sequence[xr.Dataset],
    time_labels: Sequence[TimeLabel],
    *,
    time_dim: str = "time",
    dim_order: tuple[str, ...] | None = None,
    compat: str = "override",
) -> xr.Dataset:
    """Concatenate static datasets along a new or existing *time_dim*."""
    if len(datasets) != len(time_labels):
        raise ValueError("datasets and time_labels length mismatch")
    if not datasets:
        raise ValueError("datasets is empty")
    parts: list[xr.Dataset] = []
    for ds, t in zip(datasets, time_labels, strict=True):
        parts.append(ds.expand_dims({time_dim: [np.datetime64(t)]}))
    merged = xr.concat(
        parts,
        dim=time_dim,
        join="exact",
        coords="minimal",
        compat=compat,
    )
    if dim_order:
        merged = merged.transpose(*dim_order, missing_dims="ignore")
    return merged


def class_colormap_and_legend(
    class_names: dict[int, str],
    palette_rgba: Sequence[Sequence[int]] | None = None,
    *,
    omit_legend_for: frozenset[int] = frozenset({0}),
) -> tuple[dict[int, list[int]], list[dict[str, Any]]]:
    """Build TiTiler-style colormap dict and legend rows from a class table."""
    palette = palette_rgba or _DEFAULT_CLASS_PALETTE_RGBA
    cmap: dict[int, list[int]] = {}
    legend: list[dict[str, Any]] = []
    for code in sorted(class_names):
        idx = code if 0 <= code < len(palette) else code % len(palette)
        rgba = list(palette[idx])
        cmap[code] = rgba
        if code in omit_legend_for:
            continue
        legend.append(
            {
                "value": code,
                "label": class_names[code],
                "color": f"rgba({rgba[0]},{rgba[1]},{rgba[2]},{rgba[3] / 255:.2f})",
            }
        )
    return cmap, legend


def attach_categorical_metadata(
    ds: xr.Dataset,
    variable: str,
    class_names: dict[int, str],
    *,
    palette_rgba: Sequence[Sequence[int]] | None = None,
    long_name: str | None = None,
    derived_note: str | None = None,
    attr_prefix: str = "geoaicubes",
) -> xr.Dataset:
    """Add CF ``flag_*`` and JSON colormap / legend attrs on a class raster."""
    if variable not in ds:
        raise ValueError(f"Variable {variable!r} not in dataset")
    cmap, legend = class_colormap_and_legend(class_names, palette_rgba)
    codes = [c for c in sorted(cmap) if c not in {0}]
    meanings = [class_names[c] for c in codes]
    out = ds.copy()
    out[variable].attrs.update(
        {
            "long_name": long_name or "categorical class",
            "flag_values": codes,
            "flag_meanings": " ".join(meanings),
            f"{attr_prefix}_colormap": json.dumps(cmap),
            f"{attr_prefix}_legend": json.dumps(legend),
            f"{attr_prefix}_class_table": json.dumps(class_names),
        }
    )
    if derived_note:
        out.attrs["geoaicubes_derived"] = derived_note
    return out


def derive_zarr(
    source: Path | str,
    destination: Path | str,
    transform: TransformFn,
    *,
    encoding: dict[str, Any] | None = None,
    encoding_template: Path | str | xr.Dataset | None = None,
    data_chunks: tuple[int, ...] | None = None,
    data_shards: tuple[int, ...] | None = None,
    merge_variable_encoding: dict[str, dict[str, Any]] | None = None,
    overwrite: bool = True,
) -> Path:
    """Open *source*, apply *transform*, write Zarr v3 to *destination*."""
    source_path = Path(source)
    template_ds: xr.Dataset | None = None
    close_template = False
    if encoding is None:
        if isinstance(encoding_template, xr.Dataset):
            template_ds = encoding_template
        elif encoding_template is not None:
            template_ds = open_zarr_lazy(encoding_template)
            close_template = True
        else:
            template_ds = open_zarr_lazy(source_path)
            close_template = True
    raw = open_zarr_lazy(source_path)
    try:
        derived = transform(raw)
        if encoding is None:
            assert template_ds is not None
            enc = encoding_from_template(
                template_ds,
                derived,
                data_chunks=data_chunks,
                data_shards=data_shards,
            )
            if merge_variable_encoding:
                for var, block in merge_variable_encoding.items():
                    enc[var] = encoding_subset(block)
        else:
            enc = encoding
        out = write_zarr_v3(derived, destination, enc, overwrite=overwrite)
        with contextlib.suppress(Exception):
            derived.close()
        return out
    finally:
        with contextlib.suppress(Exception):
            raw.close()
        if close_template and template_ds is not None:
            with contextlib.suppress(Exception):
                template_ds.close()


def merge_zarr_on_time(
    sources: Sequence[Path | str],
    time_labels: Sequence[TimeLabel],
    destination: Path | str,
    *,
    prepare: TransformFn | None = None,
    dim_order: tuple[str, ...] | None = None,
    data_chunks: tuple[int, ...] | None = None,
    data_shards: tuple[int, ...] | None = None,
    attrs: dict[str, Any] | None = None,
    derived_note: str | None = None,
    overwrite: bool = True,
    allow_damaged_chunks: bool = False,
    damaged_chunk_fill: int | float | None = None,
) -> Path:
    """Open each source store, optionally prepare, merge on time, write."""
    if allow_damaged_chunks and len(sources) > 1:
        return _merge_zarr_on_time_resilient(
            sources,
            time_labels,
            destination,
            prepare=prepare,
            dim_order=dim_order,
            data_chunks=data_chunks,
            data_shards=data_shards,
            attrs=attrs,
            derived_note=derived_note,
            overwrite=overwrite,
            damaged_chunk_fill=damaged_chunk_fill,
        )
    opened: list[xr.Dataset] = []
    try:
        for src in sources:
            ds = open_zarr_lazy(src)
            if prepare is not None:
                ds = prepare(ds)
            opened.append(ds)
        merged = merge_on_time(opened, time_labels, dim_order=dim_order)
        if attrs:
            merged.attrs.update(attrs)
        elif opened:
            merged.attrs.update(
                {k: v for k, v in opened[0].attrs.items() if k != "source"}
            )
        if derived_note:
            merged.attrs["geoaicubes_derived"] = derived_note
        enc = encoding_from_template(
            opened[0],
            merged,
            data_chunks=data_chunks,
            data_shards=data_shards,
        )
        merged = _chunk_dataset_from_encoding(
            merged, dim_order, data_chunks, data_var="data"
        )
        # Sharded Zarr v3 layouts treat the shard as the write unit; Dask chunks are
        # usually the inner chunk size, so safe_chunks would reject a valid layout.
        out = write_zarr_v3(
            merged, destination, enc, overwrite=overwrite, align_chunks=True
        )
        merged.close()
        return out
    finally:
        for ds in opened:
            with contextlib.suppress(Exception):
                ds.close()


def _merge_zarr_on_time_resilient(
    sources: Sequence[Path | str],
    time_labels: Sequence[TimeLabel],
    destination: Path | str,
    *,
    prepare: TransformFn | None = None,
    dim_order: tuple[str, ...] | None = None,
    data_chunks: tuple[int, ...] | None = None,
    data_shards: tuple[int, ...] | None = None,
    attrs: dict[str, Any] | None = None,
    derived_note: str | None = None,
    overwrite: bool = True,
    damaged_chunk_fill: int | float | None = None,
) -> Path:
    """Merge on time, copying later slices shard-wise with fill on read errors."""
    destination = Path(destination).resolve()
    source_paths = [Path(s).resolve() for s in sources]
    opened: list[xr.Dataset] = []
    try:
        for src in source_paths:
            ds = open_zarr_lazy(src)
            if prepare is not None:
                ds = prepare(ds)
            if dim_order:
                order_3d = tuple(d for d in dim_order if d != "time")
                if order_3d:
                    ds = ds.transpose(*order_3d, missing_dims="ignore")
            opened.append(ds)

        n_time = len(opened)
        template = opened[0]
        first_time = merge_on_time([template], [time_labels[0]], dim_order=dim_order)
        if attrs:
            first_time.attrs.update(attrs)
        else:
            first_time.attrs.update(
                {k: v for k, v in template.attrs.items() if k != "source"}
            )
        if derived_note:
            first_time.attrs["geoaicubes_derived"] = derived_note

        enc = encoding_from_template(
            template,
            first_time,
            data_chunks=data_chunks,
            data_shards=data_shards,
        )
        first_time = _chunk_dataset_from_encoding(
            first_time, dim_order, data_chunks, data_var="data"
        )
        write_zarr_v3(
            first_time,
            destination,
            enc,
            overwrite=overwrite,
            align_chunks=True,
        )
        first_time.close()

        fill = damaged_chunk_fill
        if fill is None:
            fill = _default_fill_value(template["data"].dtype)

        data_arr = zarr.open_array(destination / "data", mode="r+")
        data_arr.resize((n_time, *data_arr.shape[1:]))
        _resize_time_coordinate(destination, time_labels)

        damaged_log: list[dict[str, Any]] = []
        for ti in range(1, n_time):
            _copy_time_slice_shards(
                source_paths[ti],
                data_arr,
                ti,
                fill_value=fill,
                damaged_log=damaged_log,
            )

        if damaged_log:
            note = (
                f"{len(damaged_log)} damaged shard(s) filled with {fill!r} during merge"
            )
            logger.warning("%s → %s", destination.name, note)
            group = zarr.open_group(destination, mode="r+")
            group.attrs["geoaicubes_damaged_shards"] = json.dumps(damaged_log)
            if derived_note:
                group.attrs["geoaicubes_derived"] = f"{derived_note}; {note}"
            else:
                group.attrs["geoaicubes_derived"] = note

        consolidate_zarr_metadata(destination)
        return destination
    finally:
        for ds in opened:
            with contextlib.suppress(Exception):
                ds.close()
