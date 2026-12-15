"""Sentinel-2 NDVI openEO demo (notebook 06) — not generic interop."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pystac
import xarray as xr

from geoaicubes.demo.interop import (
    CDSE_SENTINEL2_L2A_STAC,
    NDVI_RED_NIR,
    demo_cube_subset,
    demo_subset_wgs84,
)
from geoaicubes.interop.export import export_openeo_netcdf
from geoaicubes.interop.openeo import (
    connect_backend,
    download_datacube,
    load_collection_datacube,
    load_datacube_with_netcdf_bridge,
    reduce_dimension,
    result_to_numpy,
    save_process_graph,
    temporal_dimension_name,
)
from geoaicubes.interop.subset import CubeSubset
from geoaicubes.perf.scenarios.io import _ndvi as _ndvi_from_io


def ndvi_from_red_nir(cube: Any, *, red_band: str, nir_band: str) -> Any:
    red = cube.band(red_band)
    nir = cube.band(nir_band)
    return (nir - red) / (nir + red)


def reduce_temporal_mean(cube: Any) -> Any:
    return reduce_dimension(cube, temporal_dimension_name(cube), "mean")


def build_ndvi_temporal_mean_graph(
    connection: Any,
    *,
    stac_url: str,
    subset: CubeSubset,
    red_band: str,
    nir_band: str,
) -> Any:
    from geoaicubes.interop.openeo import load_stac_datacube

    cube = load_stac_datacube(
        connection,
        stac_url=stac_url,
        subset=subset,
        bands=(red_band, nir_band),
    )
    ndvi = ndvi_from_red_nir(cube, red_band=red_band, nir_band=nir_band)
    return reduce_temporal_mean(ndvi)


def raster_slice_stats(values: np.ndarray) -> dict[str, float | int]:
    valid = np.isfinite(values)
    n_valid = int(valid.sum())
    if n_valid == 0:
        nan = float("nan")
        return {"n_valid": 0, "mean": nan, "std": nan, "min": nan, "max": nan}
    v = values[valid]
    return {
        "n_valid": n_valid,
        "mean": float(np.mean(v)),
        "std": float(np.std(v)),
        "min": float(np.min(v)),
        "max": float(np.max(v)),
    }


def comparison_metrics(a: np.ndarray, b: np.ndarray) -> dict[str, float | int]:
    """Compare equally shaped, already aligned grids on jointly finite pixels.

    Bias is the mean of b minus a. Both error metrics are NaN when the
    valid count is zero. Different shapes raise ValueError.
    """
    a_arr = np.asarray(a, dtype=np.float64)
    b_arr = np.asarray(b, dtype=np.float64)
    if a_arr.shape != b_arr.shape:
        msg = f"Shape mismatch: {a_arr.shape} vs {b_arr.shape}"
        raise ValueError(msg)
    mask = np.isfinite(a_arr) & np.isfinite(b_arr)
    n_valid = int(mask.sum())
    if n_valid == 0:
        return {"n_valid": 0, "bias": float("nan"), "mae": float("nan")}
    diff = b_arr[mask] - a_arr[mask]
    return {
        "n_valid": n_valid,
        "bias": float(np.mean(diff)),
        "mae": float(np.mean(np.abs(diff))),
    }


def xarray_ndvi_stack(
    source: str | Path | xr.Dataset,
    subset: CubeSubset,
    *,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
    item: pystac.Item | None = None,
) -> xr.DataArray:
    from geoaicubes.interop.layout import open_zarr_store, resolve_multiband_layout
    from geoaicubes.interop.subset import subset_dataset

    ds = source if isinstance(source, xr.Dataset) else open_zarr_store(source)
    layout = resolve_multiband_layout(ds, item=item)
    sliced = subset_dataset(ds, subset)
    stack = sliced[layout.array_var]
    drop_band = {"errors": "ignore"}
    red = stack.sel({layout.band_dim: red_band}).drop_vars(layout.band_dim, **drop_band)
    nir = stack.sel({layout.band_dim: nir_band}).drop_vars(layout.band_dim, **drop_band)
    spatial = [d for d in red.dims if d not in (layout.band_dim, "time", "t")]
    ndvi = xr.apply_ufunc(
        _ndvi_from_io,
        red,
        nir,
        input_core_dims=[spatial, spatial],
        output_core_dims=[spatial],
        vectorize=True,
        dask="parallelized",
        output_dtypes=[np.float32],
    )
    if "time" in stack.dims:
        ndvi = ndvi.assign_coords(time=stack.coords["time"])
    return ndvi


def temporal_mean_ndvi_reference(
    source: str | Path,
    subset: CubeSubset,
    *,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
) -> tuple[xr.DataArray, dict[str, float | int]]:
    stack = xarray_ndvi_stack(source, subset, red_band=red_band, nir_band=nir_band)
    time_dim = "time" if "time" in stack.dims else "t"
    mean_map = stack.mean(dim=time_dim, skipna=True)
    return mean_map, raster_slice_stats(mean_map.values)


def time_series_spatial_stats(
    stack: xr.DataArray | np.ndarray,
    *,
    times: np.ndarray | None = None,
    time_dim: str = "time",
) -> pd.DataFrame:
    if isinstance(stack, xr.DataArray):
        times = stack.coords[time_dim].values if times is None else times
        data = stack.values
    else:
        data = np.asarray(stack)
        if times is None:
            times = np.arange(data.shape[0])
    rows = []
    for i in range(data.shape[0]):
        stats = raster_slice_stats(data[i])
        t = times[i]
        label = (
            str(np.datetime_as_string(t, unit="D"))
            if isinstance(t, np.datetime64)
            else str(t)
        )
        rows.append({"time": label, **stats})
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class LocalNdviResult:
    array: np.ndarray
    mode: str
    load_stac_error: Exception | None = None


def run_local_ndvi_temporal_mean(
    connection: Any,
    *,
    stac_item_url: str | Path,
    zarr_store: str | Path,
    subset: CubeSubset,
    graph_path: Path,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
    stac_asset_key: str | None = "data",
) -> LocalNdviResult:
    loaded = load_datacube_with_netcdf_bridge(
        connection,
        stac_item_url=stac_item_url,
        zarr_store=zarr_store,
        subset=subset,
        bands=(red_band, nir_band),
        stac_asset_key=stac_asset_key,
    )
    ndvi_cube = reduce_temporal_mean(
        ndvi_from_red_nir(loaded.cube, red_band=red_band, nir_band=nir_band)
    )
    arr = result_to_numpy(ndvi_cube.execute())
    save_process_graph(ndvi_cube, graph_path)
    return LocalNdviResult(
        array=arr,
        mode=loaded.mode,
        load_stac_error=loaded.load_stac_error,
    )


def local_ndvi_stack(
    connection: Any,
    nc_path: str | Path,
    subset: CubeSubset,
    *,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
) -> tuple[np.ndarray, np.ndarray]:
    cube = load_collection_datacube(
        connection,
        nc_path,
        subset=subset,
        bands=(red_band, nir_band),
    )
    ndvi = ndvi_from_red_nir(cube, red_band=red_band, nir_band=nir_band)
    result = ndvi.execute()
    stack = result_to_numpy(result, keep_time=True)
    if hasattr(result, "coords") and "time" in result.coords:
        times = np.asarray(result.coords["time"].values)
    else:
        times = np.asarray(xr.open_dataset(nc_path).time.values)
    return stack, times


@dataclass(frozen=True)
class NdviSeriesComparison:
    merged: pd.DataFrame
    xarray_series: pd.DataFrame
    openeo_series: pd.DataFrame
    subset: CubeSubset


def compare_ndvi_time_series(
    connection: Any,
    zarr_store: str | Path,
    subset: CubeSubset,
    *,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
) -> NdviSeriesComparison:
    stack_xr = xarray_ndvi_stack(
        zarr_store, subset, red_band=red_band, nir_band=nir_band
    )
    nc_path = export_openeo_netcdf(zarr_store, subset, (red_band, nir_band))
    stack_local, times = local_ndvi_stack(
        connection, nc_path, subset, red_band=red_band, nir_band=nir_band
    )
    ts_xr = time_series_spatial_stats(stack_xr)
    ts_local = time_series_spatial_stats(stack_local, times=times)
    merged = ts_xr.merge(ts_local, on="time", suffixes=("_xarray", "_openeo"))
    merged["mae_openeo_vs_xarray"] = [
        comparison_metrics(stack_local[i], stack_xr.values[i])["mae"]
        for i in range(stack_xr.sizes["time"])
    ]
    return NdviSeriesComparison(
        merged=merged,
        xarray_series=ts_xr,
        openeo_series=ts_local,
        subset=subset,
    )


def cdse_enabled() -> bool:
    raw = os.environ.get("GEOAICUBES_INTEROP__RUN_CDSE", "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class CdseNdviResult:
    array: np.ndarray | None
    mode: str | None
    error: Exception | None


def run_cdse_ndvi_temporal_mean(
    subset: CubeSubset,
    *,
    output_geotiff: Path,
    graph_path: Path,
    stac_url: str = CDSE_SENTINEL2_L2A_STAC,
    red_band: str = NDVI_RED_NIR[0],
    nir_band: str = NDVI_RED_NIR[1],
) -> CdseNdviResult:
    if not cdse_enabled():
        return CdseNdviResult(array=None, mode=None, error=None)
    import rioxarray as rxr

    try:
        connection = connect_backend(
            "openeo.dataspace.copernicus.eu", authenticate_oidc=True
        )
        wgs_subset = CubeSubset(
            temporal_extent=subset.temporal_extent,
            spatial_extent=demo_subset_wgs84(subset),
        )
        cube = build_ndvi_temporal_mean_graph(
            connection,
            stac_url=stac_url,
            subset=wgs_subset,
            red_band=red_band,
            nir_band=nir_band,
        )
        download = download_datacube(cube, output_geotiff)
        if download.error is not None:
            raise download.error
        arr = rxr.open_rasterio(output_geotiff).values.squeeze().astype("float64")
        save_process_graph(cube, graph_path)
        return CdseNdviResult(array=arr, mode=f"load_stac({stac_url})", error=None)
    except Exception as exc:
        return CdseNdviResult(array=None, mode=None, error=exc)


def evolution_subset_for_field(
    field: str,
    evolution: tuple[str, str],
) -> CubeSubset:
    return demo_cube_subset(
        field=field,
        month_start=evolution[0],
        month_end=evolution[1],
    )
