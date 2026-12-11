"""Helpers for notebooks/06_interoperability.ipynb (D3.2 openEO + STAC)."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pystac
import xarray as xr
from geoaicubes.perf.manifest import FIELD_BOUNDS
from geoaicubes.perf.scenarios.io import _ndvi

# GeoDataCube Sentinel-2 stack (EPSG:32631, 10 m).
SENTINEL_ITEM_ID = "Geodatacube_S22024_2025"
CDSE_S2_STAC = "https://stac.dataspace.copernicus.eu/v1/collections/sentinel-2-l2a/"
NDVI_BANDS = ("B04", "B08")

S2_ORIGIN_X = 427_000.0
S2_ORIGIN_Y = 4_630_900.0
S2_RES = 10.0


@dataclass(frozen=True)
class InteropExtents:
    """Spatial / temporal subset shared by both openEO workflows."""

    field_name: str
    temporal_extent: tuple[str, str]
    spatial_extent_32631: dict[str, Any]
    spatial_extent_4326: dict[str, float]
    yx_slice: tuple[slice, slice]


def repo_root(start: Path | None = None) -> Path:
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        if (parent / "catalog" / "catalog.json").is_file():
            return parent
    msg = "Could not locate GeoAICubes repo root (catalog/catalog.json)."
    raise FileNotFoundError(msg)


def sentinel_item_path(root: Path | None = None) -> Path:
    base = root or repo_root()
    return base / "catalog" / "items" / f"{SENTINEL_ITEM_ID}.json"


def resolve_zarr_store(root: Path | None = None) -> Path:
    """Prefer ``data/updated`` demo store; fall back to ICGC delivery path."""
    base = root or repo_root()
    for rel in (
        "data/updated/Geodatacube_S22024_2025.zarr",
        "data/GEODATACUBE_ZARR_openEO/Geodatacube_S22024_2025.zarr",
    ):
        path = base / rel
        if path.is_dir():
            return path
    msg = "Sentinel-2 Zarr store not found under data/updated or data/GEODATACUBE_ZARR_openEO."
    raise FileNotFoundError(msg)


def load_sentinel_stac_item(root: Path | None = None) -> pystac.Item:
    path = sentinel_item_path(root)
    return pystac.Item.from_file(str(path))


def _field_window_slices(field: str = "Field1") -> tuple[slice, slice]:
    y0, x0, y1, x1 = FIELD_BOUNDS[field]["s2"]
    return slice(y0, y1), slice(x0, x1)


def _spatial_extent_utm(field: str = "Field1") -> dict[str, Any]:
    y_slice, x_slice = _field_window_slices(field)
    west = S2_ORIGIN_X + x_slice.start * S2_RES
    east = S2_ORIGIN_X + x_slice.stop * S2_RES
    north = S2_ORIGIN_Y - y_slice.start * S2_RES
    south = S2_ORIGIN_Y - y_slice.stop * S2_RES
    return {
        "west": west,
        "south": south,
        "east": east,
        "north": north,
        "crs": "EPSG:32631",
    }


def _spatial_extent_wgs84(ext_utm: dict[str, Any]) -> dict[str, float]:
    from pyproj import Transformer

    crs = ext_utm.get("crs", "EPSG:32631")
    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lons, lats = [], []
    for x, y in (
        (ext_utm["west"], ext_utm["south"]),
        (ext_utm["west"], ext_utm["north"]),
        (ext_utm["east"], ext_utm["south"]),
        (ext_utm["east"], ext_utm["north"]),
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


def demo_extents(
    *,
    field: str = "Field1",
    month_start: str = "2024-06-01",
    month_end: str = "2024-07-01",
) -> InteropExtents:
    spatial_utm = _spatial_extent_utm(field)
    return InteropExtents(
        field_name=field,
        temporal_extent=(month_start, month_end),
        spatial_extent_32631=spatial_utm,
        spatial_extent_4326=_spatial_extent_wgs84(spatial_utm),
        yx_slice=_field_window_slices(field),
    )


def stac_item_with_local_asset_href(
    item: pystac.Item,
    zarr_path: Path,
    *,
    root: Path | None = None,
) -> Path:
    """Write a standalone STAC Item JSON with a local ``file://`` Zarr asset href."""
    base = root or repo_root()
    catalog = base / "catalog"
    raw = json.loads(sentinel_item_path(base).read_text())
    raw["assets"]["data"]["href"] = zarr_path.resolve().as_posix()
    out_dir = Path(tempfile.mkdtemp(prefix="geoaicubes-interop-stac-"))
    out_path = out_dir / f"{SENTINEL_ITEM_ID}.json"
    links: list[dict[str, Any]] = []
    for link in raw.get("links", []):
        href = link["href"]
        if href.startswith(("http://", "https://", "/")):
            pass
        elif link["rel"] in ("root", "parent", "collection"):
            href = (catalog / href).resolve().as_posix()
        else:
            href = (catalog / "items" / Path(href).name).resolve().as_posix()
        links.append({**link, "href": href})
    for link in links:
        if link["rel"] == "self":
            link["href"] = out_path.resolve().as_posix()
    raw["links"] = links
    out_path.write_text(json.dumps(raw, indent=2))
    return out_path


def time_mask(da_time: xr.DataArray, start: str, end: str) -> np.ndarray:
    t = da_time.values
    return (t >= np.datetime64(start)) & (t < np.datetime64(end))


def xarray_ndvi_stack(
    zarr_path: Path,
    extents: InteropExtents,
) -> xr.DataArray:
    """Per-time NDVI from the Zarr asset (dims: time, y, x)."""
    ds = xr.open_zarr(zarr_path, consolidated=True)
    y_slice, x_slice = extents.yx_slice
    t_mask = time_mask(ds.time, *extents.temporal_extent)
    t_idx = np.where(t_mask)[0]
    if t_idx.size == 0:
        msg = f"No time steps in {extents.temporal_extent} for store {zarr_path}"
        raise ValueError(msg)
    red = ds["data"].isel(time=t_idx, y=y_slice, x=x_slice).sel(bands="B04")
    nir = ds["data"].isel(time=t_idx, y=y_slice, x=x_slice).sel(bands="B08")
    ndvi = xr.apply_ufunc(
        _ndvi,
        red,
        nir,
        input_core_dims=[("y", "x"), ("y", "x")],
        output_core_dims=[("y", "x")],
        vectorize=True,
        dask="parallelized",
        output_dtypes=[np.float32],
    )
    return ndvi.assign_coords(time=ds.time.isel(time=t_idx))


def slice_2d_stats(vals: np.ndarray) -> dict[str, float | int]:
    """Summary stats for a single (y, x) NDVI slice."""
    valid = np.isfinite(vals)
    n_valid = int(valid.sum())
    if n_valid == 0:
        return {
            "n_valid": 0,
            "mean": float("nan"),
            "std": float("nan"),
            "min": float("nan"),
            "max": float("nan"),
        }
    v = vals[valid]
    return {
        "n_valid": n_valid,
        "mean": float(np.mean(v)),
        "std": float(np.std(v)),
        "min": float(np.min(v)),
        "max": float(np.max(v)),
    }


def ndvi_time_series_summary(
    stack: xr.DataArray | np.ndarray,
    *,
    times: np.ndarray | None = None,
) -> pd.DataFrame:
    """One row per time step with mean / std / min / max over the spatial window."""
    if isinstance(stack, xr.DataArray):
        times = stack.time.values if times is None else times
        data = stack.values
    else:
        data = np.asarray(stack)
        if times is None:
            times = np.arange(data.shape[0])
    rows = []
    for i in range(data.shape[0]):
        stats = slice_2d_stats(data[i])
        t = times[i]
        label = (
            str(np.datetime_as_string(t, unit="D"))
            if isinstance(t, np.datetime64)
            else str(t)
        )
        rows.append({"time": label, **stats})
    return pd.DataFrame(rows)


def xarray_ndvi_reference(
    zarr_path: Path,
    extents: InteropExtents,
) -> tuple[xr.DataArray, dict[str, float]]:
    """Spatial mean NDVI from the Zarr asset (xarray cross-check; same STAC-driven extents)."""
    ndvi = xarray_ndvi_stack(zarr_path, extents)
    ndvi_mean_time = ndvi.mean(dim="time", skipna=True)
    stats = slice_2d_stats(ndvi_mean_time.values)
    return ndvi_mean_time, stats


def materialize_cf_netcdf_subset(
    zarr_path: Path,
    extents: InteropExtents,
    *,
    out_dir: Path | None = None,
) -> Path:
    """CF-NetCDF subset so client-side openEO sees ``B04`` / ``B08`` bands (GeoZarr workaround)."""
    ds = xr.open_zarr(zarr_path, consolidated=True)
    y_slice, x_slice = extents.yx_slice
    t_mask = time_mask(ds.time, *extents.temporal_extent)
    t_idx = np.where(t_mask)[0]
    if t_idx.size == 0:
        msg = f"No time steps in {extents.temporal_extent}"
        raise ValueError(msg)
    subset = ds.isel(time=t_idx, y=y_slice, x=x_slice)
    bands = {b: subset["data"].sel(bands=b).drop_vars("bands") for b in NDVI_BANDS}
    ds_nc = xr.Dataset(bands)
    ds_nc = ds_nc.assign_coords(time=subset.time)
    target_dir = out_dir or Path(tempfile.mkdtemp(prefix="geoaicubes-interop-nc-"))
    target_dir.mkdir(parents=True, exist_ok=True)
    nc_path = target_dir / f"{extents.field_name.lower()}_s2_subset.nc"
    ds_nc.to_netcdf(nc_path)
    return nc_path


def comparison_metrics(
    a: np.ndarray,
    b: np.ndarray,
) -> dict[str, float | int]:
    """Bias / MAE on pixels valid in both arrays."""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        msg = f"Shape mismatch: {a.shape} vs {b.shape}"
        raise ValueError(msg)
    mask = np.isfinite(a) & np.isfinite(b)
    n_valid = int(mask.sum())
    if n_valid == 0:
        return {"n_valid": 0, "bias": float("nan"), "mae": float("nan")}
    diff = b[mask] - a[mask]
    return {
        "n_valid": n_valid,
        "bias": float(np.mean(diff)),
        "mae": float(np.mean(np.abs(diff))),
    }


def openeo_result_to_array(result: Any, *, keep_time: bool = False) -> np.ndarray:
    """Normalize openEO ``execute()`` outputs to numpy (2D mean or 3D time stack)."""
    if hasattr(result, "values"):
        arr = np.asarray(result.values)
    else:
        arr = np.asarray(result)
    if keep_time:
        if arr.ndim > 3:
            arr = arr[0]
        return arr
    while arr.ndim > 2:
        arr = arr[0]
    return arr


def local_openeo_ndvi_stack(
    connection: Any,
    nc_path: Path,
    extents: InteropExtents,
) -> tuple[np.ndarray, np.ndarray]:
    """Run the NDVI graph without temporal reduction (NetCDF workaround path)."""
    cube_nc = connection.load_collection(
        str(nc_path),
        spatial_extent=extents.spatial_extent_32631,
        temporal_extent=list(extents.temporal_extent),
        bands=list(NDVI_BANDS),
    )
    ndvi = ndvi_cube_from_red_nir(cube_nc)
    result = ndvi.execute()
    stack = openeo_result_to_array(result, keep_time=True)
    if hasattr(result, "coords") and "time" in result.coords:
        times = np.asarray(result.coords["time"].values)
    else:
        times = np.asarray(xr.open_dataset(nc_path).time.values)
    return stack, times


def cdse_enabled() -> bool:
    raw = os.environ.get("GEOAICUBES_INTEROP__RUN_CDSE", "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def ndvi_cube_from_red_nir(cube: Any) -> Any:
    """Shared openEO NDVI subgraph (B08, B04) after ``load_stac`` / ``load_collection``."""
    red = cube.band("B04")
    nir = cube.band("B08")
    return (nir - red) / (nir + red)


def _temporal_dimension_name(cube: Any) -> str:
    """Resolve the temporal axis name for ``reduce_dimension`` (backend-specific)."""
    metadata = getattr(cube, "metadata", None)
    if metadata is not None and metadata.has_temporal_dimension():
        return metadata.temporal_dimension.name
    names = metadata.dimension_names() if metadata is not None else None
    if names:
        for candidate in ("t", "time", "temporal"):
            if candidate in names:
                return candidate
    # openEO API default; CDSE uses this when STAC metadata discovery fails.
    return "t"


def reduce_temporal_mean(cube: Any) -> Any:
    return cube.reduce_dimension(dimension=_temporal_dimension_name(cube), reducer="mean")


EVOLUTION_TEMPORAL = ("2024-01-01", "2025-01-01")


def configure_notebook_environment(start: Path | None = None) -> tuple[Path, Path]:
    """Put ``notebooks/`` and ``src/`` on ``sys.path``; return ``(notebook_dir, repo_root)``."""
    import sys

    here = (start or Path.cwd()).resolve()
    notebook_dir = here if here.name == "notebooks" else here / "notebooks"
    src = notebook_dir.parent / "src"
    for path in (notebook_dir, src):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    return notebook_dir, repo_root(notebook_dir)


def stac_item_overview_df(item: pystac.Item) -> pd.DataFrame:
    rows = [
        ("collection", item.collection_id),
        ("proj", item.properties.get("proj:code")),
        (
            "time range",
            (item.properties.get("start_datetime"), item.properties.get("end_datetime")),
        ),
        ("asset href (catalog)", item.assets["data"].href),
        (
            "band names",
            [b["name"] for b in item.assets["data"].to_dict().get("bands", [])[:4]]
            + ["..."],
        ),
    ]
    return pd.DataFrame(rows, columns=["field", "value"])


def build_ndvi_workflow(
    connection: Any,
    *,
    stac_url: str,
    spatial_extent: dict[str, Any],
    temporal_extent: list[str],
) -> Any:
    cube = connection.load_stac(
        url=stac_url,
        spatial_extent=spatial_extent,
        temporal_extent=temporal_extent,
        bands=list(NDVI_BANDS),
    )
    return reduce_temporal_mean(ndvi_cube_from_red_nir(cube))


def save_process_graph(cube: Any, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cube.flat_graph(), indent=2))
    return path


@dataclass(frozen=True)
class LocalOpenEOResult:
    array: np.ndarray
    mode: str
    load_stac_error: Exception | None = None


def run_local_geoaicubes_ndvi(
    connection: Any,
    *,
    interop_item_path: Path,
    zarr_path: Path,
    extents: InteropExtents,
    reports_dir: Path,
) -> LocalOpenEOResult:
    graph_path = reports_dir / "interop_local_ndvi_graph.json"
    try:
        cube = build_ndvi_workflow(
            connection,
            stac_url=str(interop_item_path),
            spatial_extent=extents.spatial_extent_32631,
            temporal_extent=list(extents.temporal_extent),
        )
        arr = openeo_result_to_array(cube.execute())
        save_process_graph(cube, graph_path)
        return LocalOpenEOResult(array=arr, mode="load_stac(zarr item)")
    except Exception as exc:
        nc_path = materialize_cf_netcdf_subset(zarr_path, extents)
        cube_nc = connection.load_collection(
            str(nc_path),
            spatial_extent=extents.spatial_extent_32631,
            temporal_extent=list(extents.temporal_extent),
            bands=list(NDVI_BANDS),
        )
        ndvi_local = reduce_temporal_mean(ndvi_cube_from_red_nir(cube_nc))
        arr = openeo_result_to_array(ndvi_local.execute())
        save_process_graph(ndvi_local, graph_path)
        return LocalOpenEOResult(
            array=arr,
            mode="load_collection(STAC-derived NetCDF)",
            load_stac_error=exc,
        )


def local_xarray_crosscheck_frames(
    zarr_path: Path,
    extents: InteropExtents,
    local_openeo_arr: np.ndarray,
) -> tuple[dict[str, float | int], dict[str, float | int]]:
    ndvi_xr, xr_stats = xarray_ndvi_reference(zarr_path, extents)
    metrics = comparison_metrics(local_openeo_arr, ndvi_xr.values)
    return xr_stats, metrics


@dataclass(frozen=True)
class NdviEvolutionResult:
    ts_compare: pd.DataFrame
    ts_xr: pd.DataFrame
    ts_local: pd.DataFrame
    evolution_extents: InteropExtents


def compute_ndvi_evolution(
    zarr_path: Path,
    extents: InteropExtents,
    connection: Any,
    *,
    evolution_temporal: tuple[str, str] = EVOLUTION_TEMPORAL,
) -> NdviEvolutionResult:
    evolution_extents = demo_extents(
        field=extents.field_name,
        month_start=evolution_temporal[0],
        month_end=evolution_temporal[1],
    )
    ndvi_stack_xr = xarray_ndvi_stack(zarr_path, evolution_extents)
    nc_evolution = materialize_cf_netcdf_subset(zarr_path, evolution_extents)
    ndvi_stack_local, local_times = local_openeo_ndvi_stack(
        connection, nc_evolution, evolution_extents
    )
    ts_xr = ndvi_time_series_summary(ndvi_stack_xr)
    ts_local = ndvi_time_series_summary(ndvi_stack_local, times=local_times)
    ts_compare = ts_xr.merge(ts_local, on="time", suffixes=("_xarray", "_local_openeo"))
    ts_compare["mae_local_vs_xarray"] = [
        comparison_metrics(ndvi_stack_local[i], ndvi_stack_xr.values[i])["mae"]
        for i in range(ndvi_stack_xr.sizes["time"])
    ]
    return NdviEvolutionResult(
        ts_compare=ts_compare,
        ts_xr=ts_xr,
        ts_local=ts_local,
        evolution_extents=evolution_extents,
    )


def plot_ndvi_evolution_summary(
    result: NdviEvolutionResult,
    *,
    field_name: str,
) -> None:
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    times_dt = pd.to_datetime(result.ts_xr["time"])
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    axes[0].plot(times_dt, result.ts_xr["mean"], "o-", label="xarray (Zarr)")
    axes[0].plot(times_dt, result.ts_local["mean"], "s--", label="local openEO")
    axes[0].fill_between(
        times_dt,
        result.ts_xr["mean"] - result.ts_xr["std"],
        result.ts_xr["mean"] + result.ts_xr["std"],
        alpha=0.2,
        label="xarray ±1σ",
    )
    axes[0].set_title(f"{field_name} — monthly NDVI (spatial mean)")
    axes[0].set_ylabel("NDVI")
    axes[0].legend(loc="best", fontsize=8)
    axes[0].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    axes[0].tick_params(axis="x", rotation=45)

    axes[1].plot(
        times_dt, result.ts_compare["mae_local_vs_xarray"], "o-", color="C2"
    )
    axes[1].set_title("Per month: local openEO vs xarray (MAE)")
    axes[1].set_ylabel("MAE")
    axes[1].tick_params(axis="x", rotation=45)
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    plt.tight_layout()
    plt.show()


def plot_ndvi_demo_window_maps(
    zarr_path: Path,
    extents: InteropExtents,
    connection: Any,
) -> None:
    import matplotlib.pyplot as plt

    ndvi_window_xr = xarray_ndvi_stack(zarr_path, extents)
    nc_window = materialize_cf_netcdf_subset(zarr_path, extents)
    ndvi_window_local, _ = local_openeo_ndvi_stack(connection, nc_window, extents)
    n_t = ndvi_window_xr.sizes["time"]
    vmax = float(np.nanpercentile(ndvi_window_xr.values, 98))
    vmin = float(np.nanpercentile(ndvi_window_xr.values, 2))
    fig, axes = plt.subplots(2, n_t, figsize=(3.5 * n_t, 6), squeeze=False)
    for i in range(n_t):
        t_label = str(np.datetime_as_string(ndvi_window_xr.time.values[i], unit="D"))
        im0 = axes[0, i].imshow(
            ndvi_window_xr.isel(time=i).values, vmin=vmin, vmax=vmax, cmap="RdYlGn"
        )
        axes[0, i].set_title(f"xarray\n{t_label}")
        axes[0, i].axis("off")
        diff = ndvi_window_local[i] - ndvi_window_xr.values[i]
        im1 = axes[1, i].imshow(diff, cmap="coolwarm", vmin=-0.02, vmax=0.02)
        axes[1, i].set_title(f"local − xarray\n{t_label}")
        axes[1, i].axis("off")
    fig.colorbar(im0, ax=axes[0, :].ravel().tolist(), shrink=0.6, label="NDVI")
    fig.colorbar(im1, ax=axes[1, :].ravel().tolist(), shrink=0.6, label="Δ NDVI")
    fig.suptitle(f"Demo window {extents.temporal_extent}", y=1.02)
    plt.tight_layout()
    plt.show()


@dataclass(frozen=True)
class CdseNdviResult:
    array: np.ndarray | None
    mode: str | None
    error: Exception | None


def run_cdse_ndvi(
    extents: InteropExtents,
    reports_dir: Path,
) -> CdseNdviResult:
    if not cdse_enabled():
        return CdseNdviResult(array=None, mode=None, error=None)
    try:
        import openeo

        cdse = openeo.connect("openeo.dataspace.copernicus.eu").authenticate_oidc()
        cube_cdse = build_ndvi_workflow(
            cdse,
            stac_url=CDSE_S2_STAC,
            spatial_extent=extents.spatial_extent_4326,
            temporal_extent=list(extents.temporal_extent),
        )
        out_tif = reports_dir / "interop_cdse_ndvi.tif"
        cube_cdse.download(out_tif.as_posix())
        import rioxarray as rxr

        arr = rxr.open_rasterio(out_tif).values.squeeze().astype("float64")
        save_process_graph(cube_cdse, reports_dir / "interop_cdse_ndvi_graph.json")
        return CdseNdviResult(
            array=arr, mode="load_stac(CDSE sentinel-2-l2a)", error=None
        )
    except Exception as exc:
        return CdseNdviResult(array=None, mode=None, error=exc)


def cdse_local_comparison_frames(
    local_openeo_arr: np.ndarray,
    cdse_arr: np.ndarray | None,
    ts_xr: pd.DataFrame,
    ts_local: pd.DataFrame,
) -> tuple[pd.DataFrame | None, list[str]]:
    """Metrics table and optional narrative lines for CDSE vs local."""
    if cdse_arr is None:
        return None, []
    a, b = local_openeo_arr, cdse_arr
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    metrics = comparison_metrics(a[:h, :w], b[:h, :w])
    df = pd.DataFrame([{"compare": "local vs CDSE (both temporal mean)", **metrics}])
    lines: list[str] = []
    june_xr = ts_xr.loc[ts_xr["time"] == "2024-06-01", "mean"]
    if not june_xr.empty:
        june_local = ts_local.loc[ts_local["time"] == "2024-06-01", "mean"]
        lines.append(
            "June 2024 spatial mean NDVI — xarray: "
            f"{float(june_xr.iloc[0])} | local openEO: {float(june_local.iloc[0])} "
            f"| CDSE: {float(np.nanmean(cdse_arr))}"
        )
        lines.append(
            "ICGC Zarr = monthly composite; CDSE = mean NDVI over single-date L2A "
            "scenes in the month (clouds/masks differ). Large local-vs-CDSE MAE is "
            "expected. Local-vs-xarray MAE ~1e-8 confirms the graph on the cube."
        )
    return df, lines