"""Statistics drive the display stretch, because dtype alone is not enough."""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr
import zarr

from geoaicubes.io.stats import (
    STATS_ATTR,
    compute_store_stats,
    read_stats,
    write_stats,
)

ORIGIN_X, ORIGIN_Y = 500000.0, 4600000.0


def _store(tmp_path, *, dtype="float32", values=None, bands=1, name="s.zarr"):
    path = tmp_path / name
    h, w = 32, 32
    if values is None:
        values = np.linspace(-7.0, 23.0, h * w, dtype=dtype).reshape(h, w)
    data = (
        np.stack([values.astype(dtype)] * bands) if bands > 1 else values.astype(dtype)
    )
    dims = ("y", "x") if bands == 1 else ("bands", "y", "x")
    coords = {"y": ORIGIN_Y - np.arange(h) - 0.5, "x": ORIGIN_X + np.arange(w) + 0.5}
    if bands > 1:
        coords["bands"] = [f"B{i:02d}" for i in range(bands)]
    ds = xr.Dataset({"data": (dims, data)}, coords=coords)
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    return path


def test_elevation_stats_are_metres_not_reflectance(tmp_path) -> None:
    """The whole point: float elevation must not be stretched 0..3000."""
    path = _store(tmp_path)
    stats = compute_store_stats(path)
    band = stats.bands[0]
    assert band.p2 < 0 < band.p98
    assert band.p98 < 30
    assert band.p98 > 15


def test_constant_band_yields_no_rescale(tmp_path) -> None:
    path = _store(tmp_path, values=np.full((32, 32), 5.0))
    stats = compute_store_stats(path)
    assert stats.rescale(0) is None


def test_write_then_read_round_trip(tmp_path) -> None:
    path = _store(tmp_path)
    stats = compute_store_stats(path)
    write_stats(path, stats)

    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        measured = read_stats(ds["data"])
    assert 0 in measured
    lo, hi = measured[0]
    assert lo == pytest.approx(stats.bands[0].p2, rel=1e-6)
    assert hi == pytest.approx(stats.bands[0].p98, rel=1e-6)


def test_read_stats_absent_returns_empty(tmp_path) -> None:
    path = _store(tmp_path)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        assert read_stats(ds["data"]) == {}


def test_read_stats_tolerates_garbage(tmp_path) -> None:
    path = _store(tmp_path)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        da = ds["data"]
        da.attrs[STATS_ATTR] = "not json"
        assert read_stats(da) == {}
        da.attrs[STATS_ATTR] = json.dumps({"bands": [{"index": "x"}]})
        assert read_stats(da) == {}


def test_multiband_stats_are_per_band(tmp_path) -> None:
    """s2 needs this: red p98 ~1274 while NIR p98 ~4572."""
    path = tmp_path / "mb.zarr"
    h = w = 16
    low = np.full((h, w), 100, "uint16")
    high = np.full((h, w), 4000, "uint16")
    data = np.stack([low, high])
    ds = xr.Dataset(
        {"data": (("bands", "y", "x"), data)},
        coords={
            "bands": ["B04", "B08"],
            "y": ORIGIN_Y - np.arange(h) - 0.5,
            "x": ORIGIN_X + np.arange(w) + 0.5,
        },
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    stats = compute_store_stats(path)
    assert len(stats.bands) == 2
    assert stats.bands[0].p98 == pytest.approx(100, rel=1e-6)
    assert stats.bands[1].p98 == pytest.approx(4000, rel=1e-6)


def test_render_prefers_measured_rescale(tmp_path) -> None:
    """A store with stats must not fall back to the dtype guess."""
    from geoaicubes.api.schemas.inventory import InventoryTime
    from geoaicubes.io.render import infer_render_capability

    path = _store(tmp_path)
    stats = compute_store_stats(path)
    write_stats(path, stats)

    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        cap = infer_render_capability(ds, "data", InventoryTime(dim="time", count=0))
    assert cap is not None
    _lo, hi = cap.defaults.rescale[0]
    assert hi < 30, f"still using the reflectance guess: {hi}"


def test_render_without_stats_uses_dtype_default(tmp_path) -> None:
    from geoaicubes.api.schemas.inventory import InventoryTime
    from geoaicubes.io.render import infer_render_capability

    path = _store(tmp_path)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        cap = infer_render_capability(ds, "data", InventoryTime(dim="time", count=0))
    assert cap is not None
    assert cap.defaults.rescale[0] == (0.0, 3000.0)


def test_stats_attribute_is_json(tmp_path) -> None:
    path = _store(tmp_path)
    stats = compute_store_stats(path)
    write_stats(path, stats)
    group = zarr.open_group(str(path), mode="r")
    raw = group["data"].attrs[STATS_ATTR]
    assert isinstance(raw, str)
    json.loads(raw)
