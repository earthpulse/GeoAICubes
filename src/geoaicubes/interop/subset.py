"""Spatial and temporal subsets for openEO interoperability."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import xarray as xr

_SPATIAL_DIM_CANDIDATES = {
    "x": ("x", "X", "lon", "longitude"),
    "y": ("y", "Y", "lat", "latitude"),
}
_TIME_DIM_CANDIDATES = ("time", "t", "temporal", "DATE")


@dataclass(frozen=True)
class CubeSubset:
    """Left-closed, right-open temporal window and openEO-style spatial bbox."""

    temporal_extent: tuple[str, str]
    spatial_extent: dict[str, Any]

    def as_list(self) -> list[str]:
        return list(self.temporal_extent)

    def as_wgs84(self) -> dict[str, float]:
        return spatial_extent_to_wgs84(self.spatial_extent)


def spatial_extent_to_wgs84(extent: dict[str, Any]) -> dict[str, float]:
    from pyproj import Transformer

    crs = extent.get("crs", "EPSG:4326")
    if str(crs).upper() in {"EPSG:4326", "OGC:CRS84", "WGS84"}:
        return {
            "west": float(extent["west"]),
            "south": float(extent["south"]),
            "east": float(extent["east"]),
            "north": float(extent["north"]),
        }
    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lons, lats = [], []
    for x, y in (
        (extent["west"], extent["south"]),
        (extent["west"], extent["north"]),
        (extent["east"], extent["south"]),
        (extent["east"], extent["north"]),
    ):
        lon, lat = transformer.transform(x, y)
        lons.append(lon)
        lats.append(lat)
    return {
        "west": min(lons),
        "south": min(lats),
        "east": max(lons),
        "north": max(lats),
    }


def _resolve_dim(ds: xr.Dataset, candidates: tuple[str, ...]) -> str:
    for name in candidates:
        if name in ds.dims or name in ds.coords:
            return name
    msg = f"None of {candidates} found in dataset dims {list(ds.dims)}."
    raise ValueError(msg)


def spatial_dim_names(ds: xr.Dataset) -> tuple[str, str]:
    return (
        _resolve_dim(ds, _SPATIAL_DIM_CANDIDATES["x"]),
        _resolve_dim(ds, _SPATIAL_DIM_CANDIDATES["y"]),
    )


def time_dim_name(ds: xr.Dataset) -> str:
    return _resolve_dim(ds, _TIME_DIM_CANDIDATES)


def temporal_index_mask(
    time_coord: xr.DataArray,
    start: str,
    end: str,
) -> np.ndarray:
    values = time_coord.values
    return (values >= np.datetime64(start)) & (values < np.datetime64(end))


def _coord_value_slice(coord: xr.DataArray, low: float, high: float) -> slice:
    """``slice`` that works for ascending or descending 1-D coordinates."""
    if low > high:
        low, high = high, low
    values = coord.values
    if values.size > 1 and float(values[0]) > float(values[-1]):
        return slice(high, low)
    return slice(low, high)


def subset_dataset(
    ds: xr.Dataset,
    subset: CubeSubset,
    *,
    time_dim: str | None = None,
) -> xr.Dataset:
    """Apply temporal and bbox filters in coordinate space (projected x/y when present)."""
    t_dim = time_dim or time_dim_name(ds)
    t_mask = temporal_index_mask(ds[t_dim], *subset.temporal_extent)
    t_idx = np.where(t_mask)[0]
    if t_idx.size == 0:
        msg = f"No time steps in {subset.temporal_extent}"
        raise ValueError(msg)
    out = ds.isel({t_dim: t_idx})
    ext = subset.spatial_extent
    if {"west", "south", "east", "north"} <= ext.keys():
        x_dim, y_dim = spatial_dim_names(out)
        out = out.sel(
            {
                x_dim: _coord_value_slice(
                    out[x_dim], float(ext["west"]), float(ext["east"])
                ),
                y_dim: _coord_value_slice(
                    out[y_dim], float(ext["south"]), float(ext["north"])
                ),
            }
        )
    return out