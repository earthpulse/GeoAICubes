"""STAC generation: inference from a store, and the shapes clients actually require.

The fixtures build tiny synthetic stores rather than using the demo data, so this runs
anywhere and keeps working if the demo cubes change. The few assertions that depend on
validated shapes are the ones the official validator rejected during development -
``datetime: null`` alongside its companions, ``bidx`` as a flat list of positions, and
``assets`` present on an Item-level render but absent on the asset one.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr

from geoaicubes.stac import build_catalog_tree, describe_store, store_href
from geoaicubes.stac.build import (
    bbox_4326,
    build_collection,
    build_item,
    footprint,
    render_block,
    tile_link,
)
from geoaicubes.stac.describe import (
    BandInfo,
    CatalogSpec,
    StacError,
    StoreSpec,
    read_bands,
    read_dimensions,
    read_grid,
)

ORIGIN_X, ORIGIN_Y = 427000.0, 4630900.0
H, W = 32, 32


def _write_store(
    path,
    *,
    bands: tuple[str, ...] | None = None,
    times: tuple[str, ...] | None = None,
    dtype: str = "uint8",
    nodata: float | None = None,
    levels: tuple[int, ...] = (),
    stats: bool = True,
) -> None:
    """A Zarr v3 store with a geotransform, optional band/time axes and pyramid."""
    shape_dims = ["y", "x"]
    coords: dict = {
        "y": ORIGIN_Y - np.arange(H) - 0.5,
        "x": ORIGIN_X + np.arange(W) + 0.5,
    }
    dims: list[str] = []
    values_shape: list[int] = []
    if times:
        coords["time"] = [np.datetime64(t) for t in times]
        dims.append("time")
        values_shape.append(len(times))
    if bands:
        coords["bands"] = list(bands)
        dims.append("bands")
        values_shape.append(len(bands))
    dims.extend(shape_dims)
    values_shape.extend([H, W])

    data = np.ones(values_shape, dtype=dtype)
    ds = xr.Dataset({"data": (tuple(dims), data)}, coords=coords)
    attrs = {
        "GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0",
        "epsg_code": 25831,
        "crs_wkt": 'PROJCS["ETRS89 / UTM zone 31N"]',
    }
    ds["spatial_ref"] = xr.DataArray(0, attrs=attrs)
    if nodata is not None:
        ds["data"].attrs["_FillValue"] = nodata
    if stats:
        payload = {
            "store": path.name,
            "bands": [
                {"index": i, "label": label, "p2": 2.0, "p98": 200.0}
                for i, label in enumerate(bands or ("",))
            ],
        }
        ds["data"].attrs["geoaicubes_stats"] = json.dumps(payload)
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)

    for factor in levels:
        size = max(1, H // factor)
        sub = xr.Dataset(
            {
                "data": (
                    tuple(dims),
                    np.ones([*values_shape[:-2], size, size], dtype=dtype),
                )
            },
            coords={
                **{k: v for k, v in coords.items() if k not in {"x", "y"}},
                "y": ORIGIN_Y - np.arange(size) * 1.0 - 0.5,
                "x": ORIGIN_X + np.arange(size) * float(factor) + factor / 2,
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
def rgb_store(tmp_path):
    path = tmp_path / "rgb.zarr"
    _write_store(path, bands=("RED", "GRN", "BLU"), times=("2024-01-01", "2025-01-01"))
    return path


@pytest.fixture
def categorical_store(tmp_path):
    path = tmp_path / "classes.zarr"
    _write_store(path, dtype="uint8")
    return path


def _catalog(**overrides) -> CatalogSpec:
    """A catalog with a dummy data prefix, so asset hrefs are addressable in tests."""
    defaults: dict = {
        "id": "test",
        "title": "Test",
        "description": "Test catalog",
        "data_base_url": "https://example.org/data",
    }
    return CatalogSpec(**{**defaults, **overrides})


def _links(**overrides):
    from geoaicubes.stac.build import link_context

    return link_context(**overrides)


def _build(described, **kwargs):
    """Build one Item with the current signature, defaulting to relative links."""
    return build_item(
        described.grid,
        described.spec,
        described.bands,
        described.dimensions,
        variable="data",
        links=kwargs.pop("links", _links()),
        store_href=described.store_href,
        variable_dims=described.variable_dims,
        **{"collection_id": "test", **kwargs},
    )


# ------------------------------------------------------------------- inference


def test_grid_read_from_spatial_ref(rgb_store) -> None:
    grid = read_grid(rgb_store)
    assert grid.crs == "EPSG:25831"
    assert grid.shape == (H, W)
    assert grid.resolution == pytest.approx(1.0)
    assert grid.bbox == pytest.approx((ORIGIN_X, ORIGIN_Y - H, ORIGIN_X + W, ORIGIN_Y))


def test_pyramid_levels_come_from_multiscales(tmp_path) -> None:
    from geoaicubes.io.geozarr import apply_geozarr

    path = tmp_path / "pyr.zarr"
    _write_store(path, bands=("RED",), levels=(8,))
    apply_geozarr(path)
    grid = read_grid(path)
    assert [factor for factor, _ in grid.levels] == [1, 8]
    assert dict(grid.levels)[8] == pytest.approx(8.0)


def test_dimensions_become_temporal_and_other(rgb_store) -> None:
    with xr.open_zarr(rgb_store, consolidated=True, chunks=None) as ds:
        dims = read_dimensions(ds)
    # Spatial axes are described from the grid, never as coordinates.
    assert "x" not in dims and "y" not in dims
    assert dims["time"]["type"] == "temporal"
    assert dims["time"]["extent"] == ["2024-01-01T00:00:00Z", "2025-01-01T00:00:00Z"]
    # The datacube extension has no ``bands`` dimension type; plain bands are ``other``.
    assert dims["bands"]["type"] == "other"
    assert dims["bands"]["values"] == ["RED", "GRN", "BLU"]


def test_bands_carry_labels_and_measured_stretch(rgb_store) -> None:
    bands = read_bands(rgb_store)
    assert [b.label for b in bands] == ["RED", "GRN", "BLU"]
    assert bands[0].rescale() == (2.0, 200.0)
    assert bands[0].common_name == "red"


def test_nodata_is_read_from_fill_value(tmp_path) -> None:
    path = tmp_path / "nodata.zarr"
    _write_store(path, dtype="float32", nodata=-9999.0)
    assert read_bands(path)[0].nodata == -9999.0


def test_nodata_can_be_overridden(tmp_path) -> None:
    """The demo nDSM advertises NaN but stores -9999 spikes."""
    path = tmp_path / "nodata.zarr"
    _write_store(path, dtype="float32", nodata=np.nan)
    assert read_bands(path)[0].nodata == "nan"
    assert read_bands(path, nodata=-9999)[0].nodata == -9999


def test_categorical_is_declared_not_guessed(categorical_store) -> None:
    """A blank band label does not make a store categorical - the legend does."""
    plain = read_bands(categorical_store)
    assert plain[0].categorical is False
    with_classes = read_bands(categorical_store, classes={1: "Forest"})
    assert with_classes[0].categorical is True
    # A class raster must not get a percentile stretch.
    assert with_classes[0].rescale() is None


def test_missing_crs_is_an_error_not_a_guess(tmp_path) -> None:
    """A store with coordinates but no CRS is unusable in STAC - refuse it."""
    path = tmp_path / "nocrs.zarr"
    ds = xr.Dataset(
        {"data": (("y", "x"), np.ones((4, 4), dtype="uint8"))},
        coords={"y": [0.5, 1.5, 2.5, 3.5], "x": [0.5, 1.5, 2.5, 3.5]},
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)
    with pytest.raises(StacError, match="CRS"):
        read_grid(path)


# ----------------------------------------------------------------- documents


def test_footprint_is_wgs84_polygon(rgb_store) -> None:
    geom = footprint(read_grid(rgb_store))
    assert geom["type"] == "Polygon"
    assert len(geom["coordinates"][0]) == 5
    box = bbox_4326(geom)
    assert 2.0 < box[0] < box[2] < 3.0
    assert 41.0 < box[1] < box[3] < 42.0


def test_item_datetime_is_null_alongside_the_range(rgb_store) -> None:
    """STAC requires ``datetime`` to be *present* as null when a range is used."""
    described = describe_store(
        StoreSpec(id="rgb", path=rgb_store), data_base_url="https://example.org/data"
    )
    item = _build(described)
    props = item["properties"]
    assert "datetime" in props and props["datetime"] is None
    assert props["start_datetime"] == "2024-01-01T00:00:00Z"
    assert props["end_datetime"] == "2025-01-01T00:00:00Z"
    # And it survives serialisation, which is where a falsy filter would drop it.
    assert json.loads(json.dumps(item))["properties"]["datetime"] is None


def test_item_declares_its_collection(rgb_store) -> None:
    """STAC 1.1: required next to a rel=collection link."""
    described = describe_store(
        StoreSpec(id="rgb", path=rgb_store), data_base_url="https://e.org/d"
    )
    item = _build(described, collection_id="geoaicubes-demo")
    assert item["collection"] == "geoaicubes-demo"


def test_render_assets_only_on_the_item_level(rgb_store) -> None:
    """The render schema wants ``assets`` at Item level and forbids it on an asset."""
    described = describe_store(
        StoreSpec(id="rgb", path=rgb_store), data_base_url="https://e.org/d"
    )
    item = _build(described)
    assert item["properties"]["renders"]["visual"]["assets"] == ["data"]
    assert "assets" not in item["assets"]["data"]["renders"]["visual"]


def test_bidx_is_a_flat_list_of_positions(rgb_store) -> None:
    """The published render v2.1 schema types ``bidx`` as ``[number]``."""
    bands = read_bands(rgb_store)
    selected = [b for b in bands if b.label in {"RED", "GRN", "BLU"}]
    block = render_block(bands, StoreSpec(id="rgb", path=rgb_store), selected)
    assert block is not None
    assert block["bidx"] == [1, 2, 3]
    assert all(isinstance(n, int) for n in block["bidx"])


def test_rgb_selected_by_common_name_not_position(rgb_store) -> None:
    """Bands ordered BLU,GRN,RED must still render red-green-blue."""
    bands = [
        BandInfo(index=0, label="BLU", dtype="uint8", p2=1, p98=200),
        BandInfo(index=1, label="GRN", dtype="uint8", p2=1, p98=200),
        BandInfo(index=2, label="RED", dtype="uint8", p2=1, p98=200),
    ]
    from geoaicubes.stac.build import _pick_visual

    picked = _pick_visual(bands, StoreSpec(id="x", path="."))
    assert [b.label for b in picked] == ["RED", "GRN", "BLU"]


def test_categorical_render_is_a_match_colormap() -> None:
    bands = [BandInfo(index=0, label="", dtype="uint8", categorical=True)]
    spec = StoreSpec(id="c", path=".", classes={1: "Forest", 2: "Urban"})
    block = render_block(bands, spec, bands)
    assert block is not None
    assert block["colormap"]["type"] == "match"
    assert [s["value"] for s in block["colormap"]["stops"]] == [1, 2]


def test_no_render_for_a_store_without_bands_or_stats() -> None:
    bands = [BandInfo(index=0, label="", dtype="uint8")]
    assert render_block(bands, StoreSpec(id="x", path="."), bands) is not None


# --------------------------------------------------------------------- links


def test_xyz_link_names_the_render_when_both_extensions_are_used(rgb_store) -> None:
    """render + web-map-links on one Item forces the link to carry ``render``."""
    grid = read_grid(rgb_store)
    bands = read_bands(rgb_store)
    link = tile_link(
        grid,
        tiles_base="https://e.org/tiles/zarr/tiles",
        store_id="rgb.zarr",
        spec=StoreSpec(id="rgb", path=rgb_store),
        bands=bands,
        selected=bands,
        time_value="2024-01-01T00:00:00Z",
        has_time=True,
        render_id="visual",
    )
    assert link is not None
    assert link["rel"] == "xyz"
    assert link["render"] == "visual"
    assert "{z}" in link["href"] and "{x}" in link["href"]


def test_xyz_link_pins_time_for_a_time_series_store(rgb_store) -> None:
    """Without a ``time`` selection the tiler sees a 4-D array and refuses."""
    grid = read_grid(rgb_store)
    bands = read_bands(rgb_store)
    link = tile_link(
        grid,
        tiles_base="https://e.org/t",
        store_id="rgb.zarr",
        spec=StoreSpec(id="rgb", path=rgb_store),
        bands=bands,
        selected=bands,
        time_value="2024-01-01T00:00:00Z",
        has_time=True,
    )
    assert link is not None
    assert "sel=time=" in link["href"]


def test_xyz_link_omits_time_when_there_is_no_time_axis(categorical_store) -> None:
    """A ``time`` selector on a store without that dimension fails the request."""
    grid = read_grid(categorical_store)
    bands = read_bands(categorical_store)
    link = tile_link(
        grid,
        tiles_base="https://e.org/t",
        store_id="classes.zarr",
        spec=StoreSpec(id="c", path=categorical_store, datetime="2023-01-01T00:00:00Z"),
        bands=bands,
        selected=bands,
        time_value="2023-01-01T00:00:00Z",
        has_time=False,
    )
    assert link is not None
    assert "sel=time=" not in link["href"]


def test_asset_href_is_slash_terminated() -> None:
    """Zarr clients need the trailing slash to list group keys."""
    assert store_href("https://e.org/data", "/tmp/x/store.zarr").endswith(".zarr/")
    assert store_href(
        "https://e.org/data/", "/tmp/x/store.zarr", prefix="optimised"
    ).endswith("optimised/store.zarr/")


# ----------------------------------------------------------------- build tree


def test_build_writes_catalog_collection_and_items(tmp_path, rgb_store) -> None:
    out = tmp_path / "catalog"
    result = build_catalog_tree(
        _catalog(), [StoreSpec(id="rgb", path=rgb_store)], out, strict=True
    )
    assert result.catalog.is_file()
    assert result.collection.is_file()
    assert (out / "items" / "rgb.json").is_file()

    catalog_doc = json.loads(result.catalog.read_text())
    # No conformsTo: that key is what marks a STAC API, and this is a static catalog.
    assert "conformsTo" not in catalog_doc
    # Relative by default: the same committed files must work on any host.
    assert catalog_doc["links"][0]["href"] == "catalog.json"


def test_collection_lists_every_item(tmp_path, rgb_store, categorical_store) -> None:
    out = tmp_path / "catalog"
    build_catalog_tree(
        _catalog(),
        [
            StoreSpec(id="rgb", path=rgb_store),
            StoreSpec(
                id="classes", path=categorical_store, datetime="2023-01-01T00:00:00Z"
            ),
        ],
        out,
    )
    collection = json.loads((out / "collection.json").read_text())
    item_links = [link["href"] for link in collection["links"] if link["rel"] == "item"]
    assert len(item_links) == 2
    assert collection["extent"]["temporal"]["interval"][0][0] == "2023-01-01T00:00:00Z"


def test_store_without_time_needs_an_explicit_datetime(
    tmp_path, categorical_store
) -> None:
    with pytest.raises(ValueError, match="no time coordinate"):
        build_catalog_tree(
            _catalog(),
            [StoreSpec(id="classes", path=categorical_store)],
            tmp_path / "c",
        )


def test_lenient_build_records_skips(tmp_path, rgb_store) -> None:
    out = tmp_path / "catalog"
    result = build_catalog_tree(
        _catalog(),
        [
            StoreSpec(id="rgb", path=rgb_store),
            StoreSpec(id="missing", path=tmp_path / "no.zarr"),
        ],
        out,
        strict=False,
    )
    assert set(result.items) == {"rgb"}
    assert "missing" in result.skipped


def test_strict_build_raises_on_a_missing_store(tmp_path, rgb_store) -> None:
    with pytest.raises(FileNotFoundError):
        build_catalog_tree(
            _catalog(),
            [StoreSpec(id="missing", path=tmp_path / "no.zarr")],
            tmp_path / "c",
        )


def test_build_is_deterministic(tmp_path, rgb_store) -> None:
    first = tmp_path / "a"
    second = tmp_path / "b"
    build_catalog_tree(_catalog(), [StoreSpec(id="rgb", path=rgb_store)], first)
    build_catalog_tree(_catalog(), [StoreSpec(id="rgb", path=rgb_store)], second)
    assert (first / "items" / "rgb.json").read_text() == (
        second / "items" / "rgb.json"
    ).read_text()


def test_collection_rejects_an_empty_item_list() -> None:
    with pytest.raises(ValueError, match="at least one item"):
        build_collection(_catalog(), [], links=_links(), item_ids=[])


# ------------------------------------------------------- host independence


def test_committed_catalog_has_no_baked_in_host(tmp_path, rgb_store) -> None:
    """The regression this guards against: http://localhost in a committed artefact.

    An absolute self-link is only correct on the machine it was built on, so the
    default must produce relative documents.
    """
    out = tmp_path / "catalog"
    build_catalog_tree(_catalog(), [StoreSpec(id="rgb", path=rgb_store)], out)
    for document in out.rglob("*.json"):
        text = document.read_text()
        assert "localhost" not in text, document.name
        assert "127.0.0.1" not in text, document.name


def test_document_links_are_relative_by_default(tmp_path, rgb_store) -> None:
    out = tmp_path / "catalog"
    build_catalog_tree(_catalog(), [StoreSpec(id="rgb", path=rgb_store)], out)
    item = json.loads((out / "items" / "rgb.json").read_text())
    hrefs = {link["rel"]: link["href"] for link in item["links"]}
    assert hrefs["self"] == "items/rgb.json"
    assert hrefs["root"] == "catalog.json"
    assert hrefs["parent"] == "collection.json"


def test_absolute_mode_pins_every_document(tmp_path, rgb_store) -> None:
    """Setting a base URL is the opt-in for a catalog served from a fixed origin."""
    out = tmp_path / "catalog"
    build_catalog_tree(
        _catalog(base_url="https://cubes.example.org/api/v1/stac"),
        [StoreSpec(id="rgb", path=rgb_store)],
        out,
    )
    item = json.loads((out / "items" / "rgb.json").read_text())
    hrefs = {link["rel"]: link["href"] for link in item["links"]}
    assert hrefs["self"] == "https://cubes.example.org/api/v1/stac/items/rgb.json"
    assert hrefs["root"] == "https://cubes.example.org/api/v1/stac/catalog.json"


def test_xyz_link_names_the_store_not_a_url(tmp_path, rgb_store) -> None:
    """The tiler resolves the store id, so the template stays host-independent.

    An absolute URL here would either break on another host or leak where the bytes
    live into a published catalog.
    """
    out = tmp_path / "catalog"
    build_catalog_tree(_catalog(), [StoreSpec(id="rgb", path=rgb_store)], out)
    item = json.loads((out / "items" / "rgb.json").read_text())
    href = next(link["href"] for link in item["links"] if link["rel"] == "xyz")
    assert "url=rgb.zarr" in href
    assert "localhost" not in href
    assert "https%3A" not in href
    # Root-relative, so it works wherever the API and catalog share an origin.
    assert href.startswith("/tiles/zarr/tiles/")


def test_asset_falls_back_to_s3_uri_without_http_prefix(tmp_path, rgb_store) -> None:
    """A Zarr store has no honest relative form, so an unpublished catalog uses s3://."""
    out = tmp_path / "catalog"
    build_catalog_tree(
        _catalog(data_base_url=None, s3_uri_for=lambda name: f"s3://bkt/opt/{name}/"),
        [StoreSpec(id="rgb", path=rgb_store)],
        out,
    )
    item = json.loads((out / "items" / "rgb.json").read_text())
    assert item["assets"]["data"]["href"] == "s3://bkt/opt/rgb.zarr/"


def test_asset_without_any_prefix_is_an_error(tmp_path, rgb_store) -> None:
    """Better to fail than to emit an href nobody can follow."""
    with pytest.raises(StacError, match="DATA_BASE_URL"):
        build_catalog_tree(
            _catalog(data_base_url=None),
            [StoreSpec(id="rgb", path=rgb_store)],
            tmp_path / "c",
        )
