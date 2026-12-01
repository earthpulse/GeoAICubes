"""The STAC API layer: a service over the static catalog, not a second catalog.

The distinction these tests protect is the thing that was wrong before: a *static
catalog* is a tree of files, so a directory URL is a 404. A *STAC API* has a Landing
Page at its root - a Catalog carrying ``conformsTo`` and links to ``conformance``,
``service-desc`` and ``data`` - and that is what lets a client discover capabilities.

Conformance choices are asserted explicitly because they change client behaviour:
declaring Item Search would make STAC Browser show a search UI, so it must stay out.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import xarray as xr
from fastapi.testclient import TestClient

from geoaicubes.api.stac_api import STAC_API_CONFORMANCE, CatalogFiles
from geoaicubes.stac import build_catalog_tree
from geoaicubes.stac.describe import CatalogSpec, StoreSpec

ORIGIN_X, ORIGIN_Y = 427000.0, 4630900.0
H, W = 16, 16


def _write_store(
    path: Path, *, bands=("RED", "GRN", "BLU"), times=("2024-01-01",)
) -> None:
    coords = {
        "time": [np.datetime64(t) for t in times],
        "bands": list(bands),
        "y": ORIGIN_Y - np.arange(H) - 0.5,
        "x": ORIGIN_X + np.arange(W) + 0.5,
    }
    ds = xr.Dataset(
        {
            "data": (
                ("time", "bands", "y", "x"),
                np.ones((len(times), len(bands), H, W), dtype="uint8"),
            )
        },
        coords=coords,
    )
    ds["spatial_ref"] = xr.DataArray(
        0,
        attrs={
            "GeoTransform": f"{ORIGIN_X} 1.0 0.0 {ORIGIN_Y} 0.0 -1.0",
            "epsg_code": 25831,
        },
    )
    ds["data"].attrs["geoaicubes_stats"] = json.dumps(
        {
            "store": path.name,
            "bands": [{"index": i, "p2": 1.0, "p98": 200.0} for i in range(len(bands))],
        }
    )
    ds.to_zarr(path, mode="w", zarr_format=3, consolidated=True)


@pytest.fixture
def catalog_dir(tmp_path) -> Path:
    """A built catalog on disk, which is what the API serves."""
    stores = tmp_path / "stores"
    stores.mkdir()
    _write_store(stores / "alpha.zarr")
    _write_store(
        stores / "beta.zarr", bands=("B02",), times=("2024-01-01", "2024-02-01")
    )
    out = tmp_path / "catalog"
    build_catalog_tree(
        CatalogSpec(
            id="test",
            title="Test",
            description="Test catalog",
            collection_id="demo",
            data_base_url="https://example.org/data",
        ),
        [
            StoreSpec(id="alpha", path=stores / "alpha.zarr"),
            StoreSpec(id="beta", path=stores / "beta.zarr"),
        ],
        out,
    )
    return out


@pytest.fixture
def client(catalog_dir, monkeypatch) -> TestClient:
    monkeypatch.setenv("GEOAICUBES_STAC__ROOT", str(catalog_dir))
    monkeypatch.setattr("geoaicubes.config.stac_root_from_env", lambda: catalog_dir)
    from geoaicubes.api.app import create_app

    return TestClient(create_app(), raise_server_exceptions=False)


# ------------------------------------------------------------- catalog files


def test_files_key_items_by_stac_id_not_filename(catalog_dir) -> None:
    """The API must look up what the document declares, not what the file is called."""
    files = CatalogFiles(catalog_dir)
    assert set(files.items) == {"alpha", "beta"}
    assert files.item("alpha") is not None
    assert files.item("alpha.zarr") is None


def test_files_report_availability(tmp_path) -> None:
    assert CatalogFiles(tmp_path).available is False
    (tmp_path / "catalog.json").write_text("{}")
    assert CatalogFiles(tmp_path).available is True


# ------------------------------------------------------------- the root URL


def test_root_without_slash_is_not_a_404(client) -> None:
    """The bug this fixes: a STAC API root is a resource, not a directory listing."""
    response = client.get("/api/v1/stac")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")


def test_root_with_slash_is_the_same_document(client) -> None:
    assert client.get("/api/v1/stac").json() == client.get("/api/v1/stac/").json()


def test_root_is_a_catalog_with_conformance(client) -> None:
    landing = client.get("/api/v1/stac").json()
    assert landing["type"] == "Catalog"
    assert landing["stac_version"].startswith("1.")
    assert landing["conformsTo"] == list(STAC_API_CONFORMANCE)


def test_root_advertises_the_required_link_relations(client) -> None:
    """``core`` needs self/root/service-desc; ``data`` is how collections are found."""
    links = {link["rel"] for link in client.get("/api/v1/stac").json()["links"]}
    assert {"self", "root", "conformance", "service-desc", "data"} <= links


def test_root_links_are_absolute_so_clients_can_follow_them(client) -> None:
    """A landing page advertises endpoints; relative hrefs would break elsewhere."""
    landing = client.get("/api/v1/stac").json()
    for link in landing["links"]:
        if link["rel"] in {"self", "root", "conformance", "service-desc", "data"}:
            assert link["href"].startswith("http://testserver/api/v1/stac")


def test_root_honours_a_forwarded_https_scheme(client) -> None:
    """Behind a TLS-terminating proxy the ASGI scheme is http; links must not be."""
    landing = client.get("/api/v1/stac", headers={"x-forwarded-proto": "https"}).json()
    self_link = next(link for link in landing["links"] if link["rel"] == "self")
    assert self_link["href"].startswith("https://")


def test_item_search_is_not_declared(client) -> None:
    """Declaring it would oblige a /search endpoint and change client behaviour."""
    landing = client.get("/api/v1/stac").json()
    assert not any("item-search" in uri for uri in landing["conformsTo"])
    assert not any("search" == link["rel"] for link in landing["links"])


# -------------------------------------------------------------- conformance


def test_conformance_endpoint_matches_the_landing_page(client) -> None:
    landing = client.get("/api/v1/stac").json()
    conformance = client.get("/api/v1/stac/conformance").json()
    assert conformance["conformsTo"] == landing["conformsTo"]


# ---------------------------------------------------------------- collections


def test_collections_lists_the_one_collection(client) -> None:
    body = client.get("/api/v1/stac/collections").json()
    assert [c["id"] for c in body["collections"]] == ["demo"]


def test_collection_links_to_its_items_endpoint(client) -> None:
    """``items`` (plural) is the Collections conformance class link, not ``item``."""
    collection = client.get("/api/v1/stac/collections/demo").json()
    rels = {link["rel"]: link["href"] for link in collection["links"]}
    assert rels["items"].endswith("/collections/demo/items")
    # The per-item file links belong to the static tree, not the API representation.
    assert "item" not in rels


def test_unknown_collection_is_404(client) -> None:
    assert client.get("/api/v1/stac/collections/nope").status_code == 404


def test_unknown_collection_items_is_404(client) -> None:
    assert client.get("/api/v1/stac/collections/nope/items").status_code == 404


# ---------------------------------------------------------------------- items


def test_items_returns_a_feature_collection(client) -> None:
    body = client.get("/api/v1/stac/collections/demo/items").json()
    assert body["type"] == "FeatureCollection"
    assert body["numberMatched"] == 2
    assert {f["id"] for f in body["features"]} == {"alpha", "beta"}


def test_items_honours_limit(client) -> None:
    body = client.get("/api/v1/stac/collections/demo/items?limit=1").json()
    assert body["numberReturned"] == 1
    assert body["numberMatched"] == 2


def test_items_rejects_a_nonsense_limit(client) -> None:
    assert client.get("/api/v1/stac/collections/demo/items?limit=0").status_code == 400


def test_single_item_is_served_as_geojson(client) -> None:
    response = client.get("/api/v1/stac/collections/demo/items/alpha")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/geo+json")
    body = response.json()
    assert body["id"] == "alpha"
    assert body["collection"] == "demo"


def test_unknown_item_is_404(client) -> None:
    assert client.get("/api/v1/stac/collections/demo/items/nope").status_code == 404


def test_collection_links_point_at_api_routes(client) -> None:
    """The static file's links are relative to the catalog dir, so the API rewrites

    ``collection.json`` served from ``/collections/demo`` would otherwise resolve to
    ``/api/v1/stac/collections/demo/collection.json`` and 404.
    """
    collection = client.get("/api/v1/stac/collections/demo").json()
    rels = {link["rel"]: link["href"] for link in collection["links"]}
    assert rels["self"] == "http://testserver/api/v1/stac/collections/demo"
    assert rels["root"] == "http://testserver/api/v1/stac"
    assert rels["items"].endswith("/collections/demo/items")


def test_item_links_point_at_api_routes(client) -> None:
    item = client.get("/api/v1/stac/collections/demo/items/alpha").json()
    rels = {link["rel"]: link["href"] for link in item["links"]}
    assert rels["self"].endswith("/collections/demo/items/alpha")
    assert rels["parent"].endswith("/collections/demo")
    assert rels["root"] == "http://testserver/api/v1/stac"


def test_item_keeps_its_data_links(client) -> None:
    """Navigation links are rewritten; the tile and asset contract must not be."""
    item = client.get("/api/v1/stac/collections/demo/items/alpha").json()
    links = [link for link in item["links"] if link["rel"] == "xyz"]
    assert links, "expected an xyz web-map link"
    assert links[0]["href"].startswith("/tiles/zarr/")
    # Assets come from the data prefix, untouched by the API layer.
    assert item["assets"]["data"]["href"].endswith("/alpha.zarr/")


def test_items_feature_collection_links_are_api_urls(client) -> None:
    body = client.get("/api/v1/stac/collections/demo/items").json()
    for feature in body["features"]:
        rels = {link["rel"]: link["href"] for link in feature["links"]}
        assert rels["self"].startswith("http://testserver/api/v1/stac/collections/demo")


# ------------------------------------------------------------ static coexistence


def test_static_documents_still_served_alongside_the_api(client) -> None:
    """The API is a view over the same files; both must remain reachable."""
    assert client.get("/api/v1/stac/catalog.json").status_code == 200
    assert client.get("/api/v1/stac/items/alpha.json").status_code == 200


def test_api_does_not_shadow_static_paths(client) -> None:
    """``/items/x.json`` must not be caught by the ``/collections`` routes."""
    static_item = client.get("/api/v1/stac/items/alpha.json").json()
    api_item = client.get("/api/v1/stac/collections/demo/items/alpha").json()
    assert static_item["id"] == api_item["id"]


# ------------------------------------------------------------------- degraded


def test_api_reports_503_when_no_catalog_is_built(tmp_path, monkeypatch) -> None:
    """A clearer failure than a 404: the service exists but has nothing to serve."""
    empty = tmp_path / "empty"
    empty.mkdir()
    files = CatalogFiles(empty)
    from fastapi import FastAPI

    from geoaicubes.api.stac_api import mount_stac_api

    app = FastAPI()
    mount_stac_api(app, files)
    response = TestClient(app).get("/api/v1/stac")
    assert response.status_code == 503
    assert "stac build" in response.json()["detail"]
