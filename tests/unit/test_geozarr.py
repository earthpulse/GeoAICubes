"""GeoZarr convention metadata: additive, valid, and ignorable by old readers."""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr
import zarr

from geoaicubes.io.geozarr import (
    CONVENTIONS,
    MULTISCALES_UUID,
    apply_geozarr,
    build_multiscales,
    collect_levels,
    geozarr_attributes,
    load_layout,
    summarise,
)
from geoaicubes.io.levels import level_from_query

ORIGIN_X, ORIGIN_Y = 500000.0, 4600000.0
H, W = 64, 64


def _write_level(path, factor: int, size: int) -> None:
    sub = xr.Dataset(
        {
            "data": (
                ("time", "bands", "y", "x"),
                np.ones((1, 1, size, size), dtype="uint8"),
            )
        },
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(size) * factor - factor / 2,
            "x": ORIGIN_X + np.arange(size) * factor + factor / 2,
        },
    )
    sub["spatial_ref"] = xr.DataArray(
        0,
        attrs={
            "GeoTransform": f"{ORIGIN_X} {factor} 0.0 {ORIGIN_Y} 0.0 -{factor}",
            "epsg_code": 25831,
        },
    )
    sub.to_zarr(
        path,
        group=f"overviews/L{factor}",
        mode="a",
        zarr_format=3,
        consolidated=False,
    )


@pytest.fixture
def pyramid(tmp_path):
    path = tmp_path / "pyr.zarr"
    ds = xr.Dataset(
        {
            "data": (
                ("time", "bands", "y", "x"),
                np.ones((1, 1, H, W), dtype="uint8"),
            )
        },
        coords={
            "time": [np.datetime64("2024-01-01")],
            "bands": ["a"],
            "y": ORIGIN_Y - np.arange(H) - 0.5,
            "x": ORIGIN_X + np.arange(W) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0,
        attrs={
            "GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0",
            "epsg_code": 25831,
            "crs_wkt": 'PROJCS["ETRS89 / UTM zone 31N"]',
        },
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    _write_level(path, 8, H // 8)
    _write_level(path, 64, H // 64)
    return path


def test_all_three_conventions_are_declared(pyramid) -> None:
    apply_geozarr(pyramid)
    attrs = dict(zarr.open_group(str(pyramid), mode="r").attrs)
    names = [c["name"] for c in attrs["zarr_conventions"]]
    assert names == ["multiscales", "proj", "spatial"]
    uuids = {c["uuid"] for c in attrs["zarr_conventions"]}
    assert MULTISCALES_UUID in uuids


def test_schema_urls_carry_a_version_tag(pyramid) -> None:
    """An unversioned schema_url would silently drift when v1 lands."""
    for conv in CONVENTIONS:
        assert "/refs/tags/v" in conv["schema_url"]


def test_levels_listed_finest_first(pyramid) -> None:
    apply_geozarr(pyramid)
    layout = load_layout(pyramid)
    assert [e["asset"] for e in layout] == ["0", "overviews/L8", "overviews/L64"]


def test_only_the_root_entry_has_no_derived_from(pyramid) -> None:
    apply_geozarr(pyramid)
    layout = load_layout(pyramid)
    assert "derived_from" not in layout[0]
    assert layout[1]["derived_from"] == "0"
    assert layout[2]["derived_from"] == "overviews/L8"


def test_relative_scale_is_the_ratio_to_the_parent(pyramid) -> None:
    """8 -> 64 is a ratio of 8, not 64. Absolute resolution is in spatial:transform."""
    apply_geozarr(pyramid)
    layout = load_layout(pyramid)
    assert layout[1]["transform"]["scale"] == [8.0, 8.0]
    assert layout[2]["transform"]["scale"] == [8.0, 8.0]


def test_absolute_position_per_level_in_spatial_transform(pyramid) -> None:
    """This is what was missing when levels rendered blank.

    Order is GDAL's ``[dx, 0, x0, 0, dy, y0]``.
    """
    apply_geozarr(pyramid)
    layout = load_layout(pyramid)
    assert layout[0]["spatial:transform"][0] == pytest.approx(1.0)
    assert layout[1]["spatial:transform"][0] == pytest.approx(8.0)
    assert layout[2]["spatial:transform"][0] == pytest.approx(64.0)
    for entry in layout:
        assert len(entry["spatial:transform"]) == 6
        assert entry["spatial:transform"][2] == pytest.approx(ORIGIN_X)
        assert entry["spatial:transform"][5] == pytest.approx(ORIGIN_Y)


def test_spatial_shape_per_level(pyramid) -> None:
    apply_geozarr(pyramid)
    layout = load_layout(pyramid)
    assert layout[0]["spatial:shape"] == [H, W]
    assert layout[1]["spatial:shape"] == [H // 8, W // 8]


def test_proj_code_read_from_spatial_ref(pyramid) -> None:
    apply_geozarr(pyramid)
    attrs = dict(zarr.open_group(str(pyramid), mode="r").attrs)
    assert attrs["proj:code"] == "EPSG:25831"


def test_bbox_covers_the_base_extent(pyramid) -> None:
    apply_geozarr(pyramid)
    attrs = dict(zarr.open_group(str(pyramid), mode="r").attrs)
    minx, miny, maxx, maxy = attrs["spatial:bbox"]
    assert minx == pytest.approx(ORIGIN_X)
    assert maxx == pytest.approx(ORIGIN_X + W)
    assert maxy == pytest.approx(ORIGIN_Y)
    assert miny == pytest.approx(ORIGIN_Y - H)


def test_existing_keys_are_preserved(pyramid) -> None:
    """Additive: the old overview metadata must survive."""
    group = zarr.open_group(str(pyramid), mode="r+")
    group.attrs["geoaicubes_overviews"] = json.dumps([{"level": "L8"}])
    apply_geozarr(pyramid)
    attrs = dict(zarr.open_group(str(pyramid), mode="r").attrs)
    assert "geoaicubes_overviews" in attrs
    assert "multiscales" in attrs


def test_a_convention_unaware_reader_still_works(pyramid) -> None:
    """The spec requires old readers to be unaffected."""
    before = xr.open_zarr(pyramid, consolidated=True, chunks=None)["data"].values.copy()
    apply_geozarr(pyramid)
    after = xr.open_zarr(pyramid, consolidated=True, chunks=None)["data"].values
    np.testing.assert_array_equal(before, after)


def test_apply_is_idempotent(pyramid) -> None:
    first = apply_geozarr(pyramid)
    second = apply_geozarr(pyramid)
    assert first["multiscales"] == second["multiscales"]


def test_store_without_overviews_gets_proj_but_empty_layout(tmp_path) -> None:
    path = tmp_path / "flat.zarr"
    ds = xr.Dataset(
        {"data": (("y", "x"), np.ones((16, 16), dtype="uint8"))},
        coords={
            "y": ORIGIN_Y - np.arange(16) - 0.5,
            "x": ORIGIN_X + np.arange(16) + 0.5,
        },
    )
    ds["spatial_ref"] = xr.DataArray(
        0, attrs={"GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0"}
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    attrs = apply_geozarr(path)
    assert attrs["multiscales"]["layout"][0]["asset"] == "0"
    assert attrs["zarr_conventions"]


def test_collect_levels_reads_transforms(pyramid) -> None:
    levels = collect_levels(pyramid)
    assert [lv.factor for lv in levels] == [1, 8, 64]
    assert levels[1].transform[1] == pytest.approx(8.0)


def test_build_multiscales_handles_empty() -> None:
    assert build_multiscales([]) == {"layout": []}


def test_summarise_reports_state(pyramid) -> None:
    apply_geozarr(pyramid)
    info = summarise(pyramid)
    assert info["proj_code"] == "EPSG:25831"
    assert len(info["levels"]) == 3
    assert info["has_spatial_transform"] is True


def test_tiler_prefers_multiscales_layout(pyramid) -> None:
    """The layout gives resolution without opening any level."""
    apply_geozarr(pyramid)
    level = level_from_query(pyramid, zoom=10)
    assert level is not None
    assert level.group == "overviews/L64"


def test_tiler_falls_back_without_geozarr_metadata(pyramid) -> None:
    """A store built before this existed must still serve levels."""
    assert level_from_query(pyramid, zoom=10) is not None


def test_missing_store_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        apply_geozarr(tmp_path / "nope.zarr")


def test_geozarr_attributes_are_json_serialisable(pyramid) -> None:
    """They go into zarr.json, so no numpy scalars may leak in."""
    attrs = geozarr_attributes(pyramid)
    json.dumps(attrs)
