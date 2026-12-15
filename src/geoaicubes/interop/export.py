"""Export GeoZarr subsets to openEO-friendly CF-NetCDF (per-band variables)."""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path

import pystac
import xarray as xr

from geoaicubes.interop.layout import (
    MultibandLayout,
    open_zarr_store,
    resolve_multiband_layout,
)
from geoaicubes.interop.subset import CubeSubset, subset_dataset


def bands_as_data_variables(
    ds: xr.Dataset,
    bands: Sequence[str],
    layout: MultibandLayout,
) -> xr.Dataset:
    """Split multiband stack into variables (openEO ``load_collection`` style)."""
    array = ds[layout.array_var]
    if layout.band_dim not in array.dims:
        msg = (
            f"Band dimension {layout.band_dim!r} not in "
            f"{layout.array_var!r} dims {array.dims}."
        )
        raise ValueError(msg)
    available = {str(v) for v in array.coords[layout.band_dim].values}
    missing = [b for b in bands if b not in available]
    if missing:
        msg = (
            f"Requested bands {missing} not in {layout.band_dim} "
            f"coordinate {sorted(available)}."
        )
        raise ValueError(msg)
    variables = {
        band: array.sel({layout.band_dim: band}).drop_vars(
            layout.band_dim, errors="ignore"
        )
        for band in bands
    }
    out = xr.Dataset(variables)
    time_dim = next((d for d in ("time", "t") if d in array.dims), None)
    if time_dim is not None and time_dim in ds.coords:
        out = out.assign_coords({time_dim: ds[time_dim]})
    return out


def export_openeo_netcdf(
    source: str | Path | xr.Dataset,
    subset: CubeSubset,
    bands: Sequence[str],
    *,
    layout: MultibandLayout | None = None,
    item: pystac.Item | None = None,
    asset_key: str | None = None,
    out_dir: Path | None = None,
    filename: str = "openeo_subset.nc",
) -> Path:
    """Materialise a bbox/time subset as CF-NetCDF with one variable per band name.

    Client-side openEO currently loads NetCDF/GeoTIFF collections more reliably than
    multiband GeoZarr STAC Items; this bridge keeps the canonical Zarr + STAC catalog
    unchanged while producing a file ``load_collection`` can ingest.
    """
    if isinstance(source, xr.Dataset):
        ds = source
    else:
        ds = open_zarr_store(source)
    layout = layout or resolve_multiband_layout(ds, item=item, asset_key=asset_key)
    sliced = subset_dataset(ds, subset)
    ds_nc = bands_as_data_variables(sliced, bands, layout)
    target_dir = out_dir or Path(tempfile.mkdtemp(prefix="geoaicubes-openeo-nc-"))
    target_dir.mkdir(parents=True, exist_ok=True)
    nc_path = target_dir / filename
    ds_nc.to_netcdf(nc_path)
    return nc_path
