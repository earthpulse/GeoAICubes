"""Generic openEO export bridge (no openEO client required)."""

from __future__ import annotations

import numpy as np
import xarray as xr

from geoaicubes.interop.export import bands_as_data_variables, export_openeo_netcdf
from geoaicubes.interop.layout import MultibandLayout, resolve_multiband_layout
from geoaicubes.interop.subset import CubeSubset, subset_dataset


def _synthetic_cube() -> xr.Dataset:
    times = np.array(
        ["2024-01-01", "2024-02-01", "2024-03-01"],
        dtype="datetime64[ns]",
    )
    y = np.linspace(100.0, 90.0, 5)
    x = np.linspace(10.0, 14.0, 5)
    bands = ["R", "N"]
    data = xr.DataArray(
        np.arange(3 * 2 * 5 * 5, dtype=np.uint16).reshape(3, 2, 5, 5),
        dims=("time", "bands", "y", "x"),
        coords={"time": times, "bands": bands, "y": y, "x": x},
        name="reflectance",
    )
    return data.to_dataset()


def test_resolve_multiband_layout():
    layout = resolve_multiband_layout(_synthetic_cube())
    assert layout.array_var == "reflectance"
    assert layout.band_dim == "bands"


def test_subset_and_export_netcdf(tmp_path):
    ds = _synthetic_cube()
    subset = CubeSubset(
        temporal_extent=("2024-02-01", "2024-03-01"),
        spatial_extent={"west": 10.0, "south": 92.0, "east": 12.0, "north": 98.0},
    )
    sliced = subset_dataset(ds, subset)
    assert sliced.sizes["time"] == 1
    layout = resolve_multiband_layout(ds)
    nc_ds = bands_as_data_variables(sliced, ("R", "N"), layout)
    assert set(nc_ds.data_vars) == {"R", "N"}

    store = tmp_path / "cube.zarr"
    ds.to_zarr(store, consolidated=True)
    nc_path = export_openeo_netcdf(store, subset, ("R", "N"), out_dir=tmp_path)
    assert nc_path.is_file()
    assert nc_path.stat().st_size > 0