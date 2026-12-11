"""Notebook-only helpers for 06_interoperability (plots + thin demo aliases)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from geoaicubes.demo.interop import (
    CDSE_SENTINEL2_L2A_STAC,
    DEMO_SENTINEL_ITEM_ID,
    NDVI_RED_NIR,
    catalog_dir,
    demo_cube_subset,
    load_demo_sentinel_item,
    resolve_demo_sentinel_zarr,
    sentinel_item_path,
)
from geoaicubes.demo.openeo_sentinel_ndvi import (
    CdseNdviResult,
    LocalNdviResult,
    NdviSeriesComparison,
    build_ndvi_temporal_mean_graph,
    cdse_enabled,
    compare_ndvi_time_series,
    comparison_metrics,
    evolution_subset_for_field,
    local_ndvi_stack,
    run_cdse_ndvi_temporal_mean,
    run_local_ndvi_temporal_mean,
    temporal_mean_ndvi_reference,
    time_series_spatial_stats,
    xarray_ndvi_stack,
)
from geoaicubes.interop.openeo import result_to_numpy
from geoaicubes.interop.stac import item_overview_dataframe, materialize_item_with_asset_hrefs
from geoaicubes.interop.subset import CubeSubset

SENTINEL_ITEM_ID = DEMO_SENTINEL_ITEM_ID
CDSE_S2_STAC = CDSE_SENTINEL2_L2A_STAC
NDVI_BANDS = NDVI_RED_NIR
InteropExtents = CubeSubset
EVOLUTION_TEMPORAL = ("2024-01-01", "2025-01-01")
LocalOpenEOResult = LocalNdviResult
NdviEvolutionResult = NdviSeriesComparison
openeo_result_to_array = result_to_numpy
build_ndvi_workflow = build_ndvi_temporal_mean_graph


def repo_root(start: Path | None = None) -> Path:
    from geoaicubes.config import project_root

    if start is not None:
        for parent in [start.resolve(), *start.resolve().parents]:
            if (parent / "catalog" / "catalog.json").is_file():
                return parent
    return project_root()


def configure_notebook_environment(start: Path | None = None) -> tuple[Path, Path]:
    here = (start or Path.cwd()).resolve()
    notebook_dir = here if here.name == "notebooks" else here / "notebooks"
    src = notebook_dir.parent / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    return notebook_dir, repo_root(notebook_dir)


resolve_zarr_store = resolve_demo_sentinel_zarr
load_sentinel_stac_item = load_demo_sentinel_item
demo_extents = demo_cube_subset
stac_item_overview_df = item_overview_dataframe


def stac_item_with_local_asset_href(item, zarr_path: Path, *, root: Path | None = None) -> Path:
    return materialize_item_with_asset_hrefs(
        sentinel_item_path(root),
        {"data": zarr_path},
        catalog_root=catalog_dir(root),
    )


def run_local_geoaicubes_ndvi(connection, *, interop_item_path, zarr_path, extents, reports_dir):
    return run_local_ndvi_temporal_mean(
        connection,
        stac_item_url=interop_item_path,
        zarr_store=zarr_path,
        subset=extents,
        graph_path=reports_dir / "interop_local_ndvi_graph.json",
    )


def local_xarray_crosscheck_frames(zarr_path, extents, local_openeo_arr):
    ndvi_xr, xr_stats = temporal_mean_ndvi_reference(zarr_path, extents)
    return xr_stats, comparison_metrics(local_openeo_arr, ndvi_xr.values)


def compute_ndvi_evolution(
    zarr_path,
    extents,
    connection,
    *,
    evolution_temporal=EVOLUTION_TEMPORAL,
    field: str = "Field1",
):
    evolution_extents = evolution_subset_for_field(field, evolution_temporal)
    return compare_ndvi_time_series(connection, zarr_path, evolution_extents)


def run_cdse_ndvi(extents, reports_dir):
    return run_cdse_ndvi_temporal_mean(
        extents,
        output_geotiff=reports_dir / "interop_cdse_ndvi.tif",
        graph_path=reports_dir / "interop_cdse_ndvi_graph.json",
    )


def cdse_local_comparison_frames(local_openeo_arr, cdse_arr, ts_xr, ts_local):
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


def plot_ndvi_evolution_summary(result: NdviSeriesComparison, *, field_name: str) -> None:
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    ts_xr = result.xarray_series
    ts_local = result.openeo_series
    times_dt = pd.to_datetime(ts_xr["time"])
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    axes[0].plot(times_dt, ts_xr["mean"], "o-", label="xarray (Zarr)")
    axes[0].plot(times_dt, ts_local["mean"], "s--", label="local openEO")
    axes[0].fill_between(
        times_dt,
        ts_xr["mean"] - ts_xr["std"],
        ts_xr["mean"] + ts_xr["std"],
        alpha=0.2,
        label="xarray ±1σ",
    )
    axes[0].set_title(f"{field_name} — monthly NDVI (spatial mean)")
    axes[0].set_ylabel("NDVI")
    axes[0].legend(loc="best", fontsize=8)
    axes[0].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    axes[0].tick_params(axis="x", rotation=45)

    axes[1].plot(times_dt, result.merged["mae_openeo_vs_xarray"], "o-", color="C2")
    axes[1].set_title("Per month: local openEO vs xarray (MAE)")
    axes[1].set_ylabel("MAE")
    axes[1].tick_params(axis="x", rotation=45)
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    plt.tight_layout()
    plt.show()


def plot_ndvi_demo_window_maps(zarr_path, extents, connection) -> None:
    import matplotlib.pyplot as plt

    from geoaicubes.interop.export import export_openeo_netcdf

    red, nir = NDVI_RED_NIR
    ndvi_window_xr = xarray_ndvi_stack(zarr_path, extents)
    nc_window = export_openeo_netcdf(zarr_path, extents, NDVI_RED_NIR)
    ndvi_window_local, _ = local_ndvi_stack(connection, nc_window, extents)
    n_t = ndvi_window_xr.sizes.get("time", ndvi_window_xr.sizes.get("t", 0))
    vmax = float(np.nanpercentile(ndvi_window_xr.values, 98))
    vmin = float(np.nanpercentile(ndvi_window_xr.values, 2))
    fig, axes = plt.subplots(2, n_t, figsize=(3.5 * n_t, 6), squeeze=False)
    time_coord = "time" if "time" in ndvi_window_xr.dims else "t"
    for i in range(n_t):
        t_val = ndvi_window_xr[time_coord].values[i]
        t_label = str(np.datetime_as_string(t_val, unit="D"))
        im0 = axes[0, i].imshow(
            ndvi_window_xr.isel({time_coord: i}).values, vmin=vmin, vmax=vmax, cmap="RdYlGn"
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