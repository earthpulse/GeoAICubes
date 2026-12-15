"""Write delivered GeoDataCube Zarr v3 stores (base arrays only).

Overview pyramids and hard-linked optimised copies live in
``geoaicubes.io.optimise`` — call :func:`write_base_cube` first, then
``geoaicubes optimise build`` when you need viewer-ready levels.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import xarray as xr

from geoaicubes.config import source_root_from_env
from geoaicubes.io import zarr_derive as zd
from geoaicubes.io.zarr_derive import TimeLabel, open_zarr_lazy, write_zarr_v3


@dataclass(frozen=True)
class ZarrLayout:
    """Chunk (and optional shard) geometry for one raster variable."""

    data_chunks: tuple[int, ...]
    data_shards: tuple[int, ...] | None = None
    align_chunks: bool = False


# Typical ``(time, y, x)`` delivery: inner chunks only (fast writes).
LAYOUT_CHUNKED_TYX = ZarrLayout(
    data_chunks=(1, 512, 512),
    data_shards=None,
    align_chunks=False,
)

# Same inner chunks with Zarr sharding on ``y``/``x`` (matches many derived stores).
LAYOUT_SHARDED_TYX = ZarrLayout(
    data_chunks=(1, 512, 512),
    data_shards=(1, 4096, 4096),
    align_chunks=True,
)


def store_path_under_source_root(store_id: str) -> Path:
    """Path under ``GEOAICUBES_SOURCE__ROOT`` (default ``data/updated``)."""
    return source_root_from_env() / store_id


def encoding_for_layout(
    template: xr.Dataset,
    target: xr.Dataset,
    layout: ZarrLayout,
    *,
    data_var: str = "data",
) -> dict:
    enc = zd.encoding_from_template(
        template,
        target,
        data_var=data_var,
        data_chunks=layout.data_chunks,
        data_shards=layout.data_shards,
    )
    if layout.data_shards is None and data_var in enc:
        enc[data_var].pop("shards", None)
    return enc


def single_time_raster_dataset(
    template: xr.Dataset,
    raster: np.ndarray,
    time_label: TimeLabel,
    *,
    variable: str = "data",
    derived_note: str | None = None,
    copy_var_attrs_from_time: int | None = -1,
) -> xr.Dataset:
    """Build a one-step ``time`` dataset using *template* coords and metadata."""
    grid = np.asarray(raster)
    if grid.ndim != 2:
        msg = f"expected 2-D raster, got shape {grid.shape}"
        raise ValueError(msg)
    if variable not in template:
        msg = f"{variable!r} not in template dataset"
        raise ValueError(msg)

    tpl_var = template[variable]
    y_ok = int(tpl_var.sizes["y"]) == grid.shape[0]
    x_ok = int(tpl_var.sizes["x"]) == grid.shape[1]
    if not y_ok or not x_ok:
        msg = (
            f"raster {grid.shape} does not match template "
            f"({tpl_var.sizes['y']}, {tpl_var.sizes['x']})"
        )
        raise ValueError(msg)

    time_coord = np.asarray([time_label])
    if "time" in tpl_var.dims:
        ref = tpl_var.isel(time=copy_var_attrs_from_time)
        var_attrs = dict(ref.attrs)
    else:
        var_attrs = dict(tpl_var.attrs)

    da = xr.DataArray(
        grid[np.newaxis, :, :],
        dims=("time", "y", "x"),
        coords={"time": time_coord, "y": template["y"], "x": template["x"]},
        attrs=var_attrs,
    )
    out = da.to_dataset(name=variable)
    if "spatial_ref" in template:
        out["spatial_ref"] = template["spatial_ref"].copy()
    out.attrs.update(template.attrs)
    if derived_note:
        out.attrs["geoaicubes_derived"] = derived_note
    return out


def write_base_cube(
    ds: xr.Dataset,
    destination: Path | str,
    *,
    encoding_template: xr.Dataset | Path | str | None = None,
    layout: ZarrLayout | None = LAYOUT_CHUNKED_TYX,
    data_var: str = "data",
    overwrite: bool = True,
) -> Path:
    """Persist *ds* as Zarr v3 without building overview levels."""
    dest = Path(destination).resolve()
    template_ds: xr.Dataset | None = None
    close_template = False
    if encoding_template is not None:
        if isinstance(encoding_template, xr.Dataset):
            template_ds = encoding_template
        else:
            template_ds = open_zarr_lazy(encoding_template)
            close_template = True

    if template_ds is not None and layout is not None:
        enc = encoding_for_layout(template_ds, ds, layout, data_var=data_var)
    elif template_ds is not None:
        enc = zd.encoding_from_template(template_ds, ds, data_var=data_var)
    elif layout is not None:
        enc = {
            data_var: {
                "chunks": layout.data_chunks,
                **(
                    {"shards": layout.data_shards}
                    if layout.data_shards is not None
                    else {}
                ),
            }
        }
        var = ds[data_var]
        ds = ds.chunk(
            {
                name: size
                for name, size in zip(var.dims, layout.data_chunks, strict=True)
            }
        )
    else:
        enc = {}

    try:
        return write_zarr_v3(
            ds,
            dest,
            enc,
            overwrite=overwrite,
            align_chunks=layout.align_chunks if layout else False,
        )
    finally:
        if close_template and template_ds is not None:
            template_ds.close()


__all__ = [
    "LAYOUT_CHUNKED_TYX",
    "LAYOUT_SHARDED_TYX",
    "ZarrLayout",
    "encoding_for_layout",
    "single_time_raster_dataset",
    "store_path_under_source_root",
    "write_base_cube",
]
