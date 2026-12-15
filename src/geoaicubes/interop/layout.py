"""Discover multiband array layout in GeoZarr-backed datasets and STAC Items."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pystac
import xarray as xr

_BAND_DIM_NAMES = ("bands", "band", "Band", "wavelength")


@dataclass(frozen=True)
class MultibandLayout:
    """One array variable with a nominal band dimension (typical GeoAICubes stack)."""

    array_var: str
    band_dim: str


def _band_dim_in_dims(dims: tuple[str, ...] | list[str]) -> str | None:
    for name in _BAND_DIM_NAMES:
        if name in dims:
            return name
    return None


def layout_from_stac_item(
    item: pystac.Item, asset_key: str | None = None
) -> MultibandLayout | None:
    """Read ``cube:variables`` when the Item declares a multiband data variable."""
    variables: dict[str, Any] = item.properties.get("cube:variables") or {}
    if not variables:
        return None
    if asset_key is not None and asset_key not in item.assets:
        msg = f"Asset {asset_key!r} not in STAC Item {item.id!r}."
        raise KeyError(msg)
    keys = [asset_key] if asset_key else list(item.assets)
    for key in keys:
        var_name = key if key in variables else None
        if var_name is None:
            for candidate, spec in variables.items():
                dims = spec.get("dimensions", [])
                if _band_dim_in_dims(dims):
                    var_name = candidate
                    break
        if var_name is None:
            continue
        dims = variables[var_name].get("dimensions", [])
        band_dim = _band_dim_in_dims(dims)
        if band_dim is not None:
            return MultibandLayout(array_var=var_name, band_dim=band_dim)
    return None


def layout_from_dataset(ds: xr.Dataset) -> MultibandLayout | None:
    for name, da in ds.data_vars.items():
        band_dim = _band_dim_in_dims(da.dims)
        if band_dim is not None:
            return MultibandLayout(array_var=name, band_dim=band_dim)
    return None


def resolve_multiband_layout(
    ds: xr.Dataset,
    *,
    item: pystac.Item | None = None,
    asset_key: str | None = None,
) -> MultibandLayout:
    if item is not None:
        from_stac = layout_from_stac_item(item, asset_key=asset_key)
        if from_stac is not None:
            return from_stac
    from_ds = layout_from_dataset(ds)
    if from_ds is not None:
        return from_ds
    msg = (
        "Could not resolve a multiband array variable (expected a band-like dimension)."
    )
    raise ValueError(msg)


def open_zarr_store(path: str | Path, *, consolidated: bool = True) -> xr.Dataset:
    return xr.open_zarr(path, consolidated=consolidated)
