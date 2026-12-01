"""Overview levels: the georeferencing traps are the point of these tests."""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr
import zarr

from geoaicubes.io.overviews import (
    build_level,
    build_pyramid,
    infer_resampling,
    level_exists,
    verify_level,
)
from geoaicubes.io.store_cache import overview_groups

RES = 1.0
ORIGIN_X, ORIGIN_Y = 500000.0, 4600000.0
H, W = 64, 64


@pytest.fixture
def store(tmp_path):
    """A small georeferenced store shaped like the demo cubes."""
    path = tmp_path / "demo.zarr"
    rng = np.random.default_rng(0)
    data = rng.integers(0, 2000, (2, 3, H, W)).astype("uint16")

    xs = ORIGIN_X + RES / 2 + np.arange(W) * RES
    ys = ORIGIN_Y - RES / 2 - np.arange(H) * RES
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": np.array(["2024-01-01", "2025-01-01"], dtype="datetime64[ns]"),
            "bands": ["B02", "B03", "B04"],
            "y": ys,
            "x": xs,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0,
        attrs={
            "crs_wkt": 'PROJCS["ETRS89 / UTM zone 31N"]',
            "epsg_code": 25831,
            "GeoTransform": f"{ORIGIN_X} {RES} 0.0 {ORIGIN_Y} 0.0 {-RES}",
        },
    )
    ds.to_zarr(
        path,
        mode="w",
        zarr_format=3,
        consolidated=True,
        encoding={"data": {"chunks": (1, 3, 32, 32), "shards": (1, 3, 64, 64)}},
    )
    return path


def test_build_level_writes_a_subgroup_not_a_sibling(store) -> None:
    """A sibling array would break xr.open_zarr for the whole store."""
    before = set(zarr.open_group(str(store), mode="r").array_keys())
    build_level(store, factor=2)
    after = set(zarr.open_group(str(store), mode="r").array_keys())
    assert before == after  # no new top-level arrays
    group = zarr.open_group(str(store), mode="r")
    assert "overviews" in set(group.group_keys())
    assert "L2" in set(group["overviews"].group_keys())


def test_base_array_still_opens_after_building(store) -> None:
    build_level(store, factor=2)
    with xr.open_zarr(store, consolidated=True, chunks=None) as ds:
        assert "data" in ds
        assert ds.sizes["y"] == H


def test_level_has_its_own_geotransform(store) -> None:
    """Inheriting the parent's transform renders blank tiles."""
    build_level(store, factor=2)
    with xr.open_zarr(
        store, group="overviews/L2", consolidated=True, chunks=None
    ) as ds:
        step = abs(float(ds["x"][1] - ds["x"][0]))
        assert step == pytest.approx(RES * 2)
        gt = ds["spatial_ref"].attrs["GeoTransform"].split()
        assert float(gt[1]) == pytest.approx(RES * 2)
        assert float(gt[5]) == pytest.approx(-RES * 2)
        assert float(gt[0]) == pytest.approx(ORIGIN_X)
        assert float(gt[3]) == pytest.approx(ORIGIN_Y)


def test_level_shape_is_decimated(store) -> None:
    built = build_level(store, factor=4)
    assert built.shape == (2, 3, H // 4, W // 4)
    assert built.resolution == pytest.approx(RES * 4)


def test_average_resampling_is_nodata_aware(tmp_path) -> None:
    """A block that is entirely nodata stays nodata, not 0."""
    path = tmp_path / "nn.zarr"
    data = np.full((1, 1, 8, 8), np.nan, dtype="float32")
    data[0, 0, 0:4, 0:4] = 4.0
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(8) - 0.5,
            "x": ORIGIN_X + np.arange(8) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    build_level(path, factor=2, resampling="average")
    with xr.open_zarr(
        path, group="overviews/L2", consolidated=True, chunks=None
    ) as out:
        arr = out["data"].values
        assert arr[0, 0, 0, 0] == pytest.approx(4.0)
        assert np.isnan(arr[0, 0, 3, 3])


def test_categorical_uses_nearest() -> None:
    """A declared class table means nearest; without one, average is right."""
    integer = xr.DataArray(
        np.ones((2, 2), dtype="uint8"),
        dims=("y", "x"),
        attrs={"geoaicubes_class_table": json.dumps({1: "forest"})},
    )
    assert infer_resampling(integer) == "nearest"

    continuous = xr.DataArray(
        np.ones((2, 2), dtype="float32"), dims=("y", "x"), attrs={}
    )
    assert infer_resampling(continuous) == "average"

    flagged = xr.DataArray(
        np.ones((2, 2), dtype="uint8"),
        dims=("y", "x"),
        attrs={"flag_values": [1, 2]},
    )
    assert infer_resampling(flagged) == "nearest"


def test_verify_level_catches_a_stale_geotransform(store) -> None:
    """The silent failure: writes fine, renders blank."""
    build_level(store, factor=2)
    verify_level(store, 2)

    meta = store / "overviews" / "L2" / "spatial_ref" / "zarr.json"
    payload = json.loads(meta.read_text())
    payload["attributes"]["GeoTransform"] = (
        f"{ORIGIN_X} {RES} 0.0 {ORIGIN_Y} 0.0 {-RES}"
    )
    meta.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match="does not match"):
        verify_level(store, 2)


def test_build_level_is_idempotent(store) -> None:
    first = build_level(store, factor=2)
    second = build_level(store, factor=2)
    assert first.shape == second.shape
    assert level_exists(store, 2)


def test_build_pyramid_records_levels(store) -> None:
    built = build_pyramid(store, levels=(2, 4))
    assert [b.name for b in built] == ["L2", "L4"]
    group = zarr.open_group(str(store), mode="r")
    recorded = json.loads(group.attrs["geoaicubes_overviews"])
    assert [e["level"] for e in recorded] == ["L2", "L4"]


def test_overview_groups_lists_levels_in_order(store) -> None:
    build_pyramid(store, levels=(2, 4))
    assert overview_groups(store) == ["overviews/L2", "overviews/L4"]


def test_overview_groups_empty_without_pyramid(store) -> None:
    assert overview_groups(store) == []


def test_missing_variable_raises(store) -> None:
    with pytest.raises(KeyError, match="nope"):
        build_level(store, variable="nope", factor=2)


def test_empty_time_steps_are_dropped(tmp_path) -> None:
    """s2 is shaped 240 with 22 real dates; building levels for NaT is waste."""
    path = tmp_path / "gappy.zarr"
    times = np.array(["2024-01-01", "NaT", "2024-02-01"], dtype="datetime64[ns]")
    data = np.ones((3, 1, 8, 8), dtype="uint16")
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": times,
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(8) - 0.5,
            "x": ORIGIN_X + np.arange(8) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    built = build_level(path, factor=2)
    assert built.shape[0] == 2  # the NaT step is gone


def test_level_exists_is_false_for_an_empty_group_dir(store) -> None:
    """A build that died after mkdir leaves a directory with no array."""
    (store / "overviews" / "L16").mkdir(parents=True)
    assert not level_exists(store, 16)


def test_indivisible_dimension_keeps_both_coords(tmp_path) -> None:
    """19600 is not divisible by 64; striding naively drops the y coordinate."""
    path = tmp_path / "odd.zarr"
    height, width = 200, 200  # 200 % 64 != 0, and still > 1 px after reducing
    data = np.ones((1, 1, height, width), dtype="uint8")
    ds = xr.Dataset(
        {"data": (("time", "bands", "y", "x"), data)},
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(height) - 0.5,
            "x": ORIGIN_X + np.arange(width) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    built = build_level(path, factor=64)
    assert built.shape == (1, 1, height // 64, width // 64)
    with xr.open_zarr(
        path, group="overviews/L64", consolidated=False, chunks=None
    ) as lv:
        assert "x" in lv.coords
        assert "y" in lv.coords
        assert lv.sizes["y"] == height // 64
    verify_level(path, 64)


def test_describe_level_reads_a_freshly_written_level(store) -> None:
    """Reading straight after a write must not depend on stale consolidated metadata."""
    from geoaicubes.io.overviews import describe_level

    build_level(store, factor=2)
    described = describe_level(store, 2)
    assert described.shape == (2, 3, H // 2, W // 2)


def test_level_keeps_time_and_bands_coords(store) -> None:
    """Losing them breaks `sel=bands=...` and leaves titiler unable to resolve dims.

    The first pyramid build wrote levels with correct pixel data but no `bands`
    coordinate, which silently made every `sel=bands=RED` request fail.
    """
    built = build_level(store, factor=2)
    assert built.shape[0] == 2
    with xr.open_zarr(
        store, group="overviews/L2", consolidated=False, chunks=None
    ) as lv:
        assert "bands" in lv.coords, "bands coordinate was dropped"
        assert "time" in lv.coords, "time coordinate was dropped"
        assert list(lv["bands"].values) == ["B02", "B03", "B04"]
        assert lv.sizes["bands"] == 3
