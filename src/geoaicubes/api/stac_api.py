"""STAC API layer over the committed static catalog (D3.1 / D3.2).

Two things are easy to confuse, and this module is careful about the difference:

* A **static catalog** is a tree of files. Clients fetch them and follow links. Any host
  serves it, but there is no root endpoint, no ``conformsTo``, and nothing to search.
* A **STAC API** is a service. The root is a *Landing Page*: a STAC Catalog carrying
  ``conformsTo`` plus links to ``conformance``, ``service-desc`` and ``data``. Listing
  the conformance classes is what tells a client "you may query me", and it is what
  makes the root URI a meaningful, non-404 resource.

This module adds the second on top of the first. It does **not** re-derive any metadata:
every document is read from the same files ``geoaicubes stac build`` wrote, so the API
and the publishable static tree cannot drift apart.

Conformance follows the EOTDL STAC API (`api.eotdl.com/stac`): *Core* + *Collections*.
Item Search is deliberately **not** declared. Declaring it obliges a `/search` endpoint;
leaving it out keeps STAC Browser in its browse-the-catalog mode rather than showing a
search UI that would have nothing to filter against.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse

from geoaicubes.config import stac_root_from_env

logger = logging.getLogger(__name__)

STAC_API_CONFORMANCE = (
    "https://api.stacspec.org/v1.0.0/core",
    "https://api.stacspec.org/v1.0.0/collections",
)

GEOJSON = "application/geo+json"
OPENAPI_MEDIA_TYPE = "application/vnd.oai.openapi+json;version=3.0"


# ------------------------------------------------------------------ catalog files


class CatalogFiles:
    """Read-only access to the generated catalog, cached in memory.

    The catalog is a build artefact: it changes when ``geoaicubes stac build`` runs, not
    per request. Caching avoids re-reading JSON on every tile-list request, and
    :meth:`reload` exists for the one case that matters - a rebuild while the API is up.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or stac_root_from_env()
        self._items: dict[str, dict[str, Any]] | None = None
        self._collection: dict[str, Any] | None = None

    @property
    def available(self) -> bool:
        return (self.root / "catalog.json").is_file()

    def reload(self) -> None:
        self._items = None
        self._collection = None

    def _read(self, relative: str) -> dict[str, Any]:
        path = self.root / relative
        if not path.is_file():
            msg = f"catalog document missing: {path}"
            raise FileNotFoundError(msg)
        return json.loads(path.read_text(encoding="utf-8"))

    @property
    def collection(self) -> dict[str, Any]:
        if self._collection is None:
            self._collection = self._read("collection.json")
        return self._collection

    @property
    def collection_id(self) -> str:
        """The collection's own id, never a guess.

        Read through :attr:`collection` rather than stored at construction: routes check
        this to decide between 200 and 404, so a hardcoded default would make every
        request miss until something else had loaded the file.
        """
        return str(self.collection.get("id") or "")

    @property
    def items(self) -> dict[str, dict[str, Any]]:
        """``{item_id: document}``, keyed by STAC id rather than filename.

        The two can differ - ``build`` names files after the store and ids after the
        spec - so the API must key by what the documents actually declare.
        """
        if self._items is None:
            items: dict[str, dict[str, Any]] = {}
            for path in sorted((self.root / "items").glob("*.json")):
                document = json.loads(path.read_text(encoding="utf-8"))
                item_id = document.get("id")
                if isinstance(item_id, str):
                    items[item_id] = document
            self._items = items
        return self._items

    def item(self, item_id: str) -> dict[str, Any] | None:
        return self.items.get(item_id)


# ------------------------------------------------------------------------ helpers


def _base(request: Request) -> str:
    """Public base URL of this API, honouring a TLS-terminating reverse proxy.

    A landing page advertises absolute endpoint URLs, so it has to know its own origin.
    Behind a proxy the ASGI scheme is ``http`` even when the client used ``https``, and
    advertising the wrong scheme makes every link fail - hence the header check, which
    is what EOTDL's implementation does too.
    """
    forwarded = request.headers.get("x-forwarded-proto")
    base = str(request.base_url).rstrip("/")
    if forwarded and forwarded.split(",")[0].strip() == "https":
        base = base.replace("http://", "https://", 1)
    return base


def _stac_root(request: Request) -> str:
    """Absolute URL of the STAC API root, without a trailing slash."""
    return f"{_base(request)}{request.scope.get('root_path', '')}/api/v1/stac"


def landing_page(files: CatalogFiles, request: Request) -> dict[str, Any]:
    """The Landing Page: a Catalog that declares what the service can do."""
    root = _stac_root(request)
    collection_id = files.collection_id
    links: list[dict[str, Any]] = [
        {"rel": "self", "type": "application/json", "href": root},
        {"rel": "root", "type": "application/json", "href": root},
        {
            "rel": "conformance",
            "type": "application/json",
            "href": f"{root}/conformance",
        },
        {
            "rel": "service-desc",
            "type": OPENAPI_MEDIA_TYPE,
            "href": f"{root}/api",
        },
        {"rel": "service-doc", "type": "text/html", "href": f"{root}/api.html"},
        {"rel": "data", "type": "application/json", "href": f"{root}/collections"},
        {
            "rel": "child",
            "type": "application/json",
            "href": f"{root}/collections/{collection_id}",
            "title": files.collection.get("title") or collection_id,
        },
    ]
    # Item links straight off the root: valid for a catalog this small, and it lets a
    # client reach the data without knowing the collection id.
    links.extend(
        {
            "rel": "item",
            "type": GEOJSON,
            "href": f"{root}/collections/{collection_id}/items/{item_id}",
            "title": item.get("properties", {}).get("title") or item_id,
        }
        for item_id, item in files.items.items()
    )
    return {
        "type": "Catalog",
        "stac_version": "1.1.0",
        "id": "geoaicubes-stac-api",
        "title": "GeoAICubes STAC API",
        "description": (
            "ICGC GeoDataCubes demo subset (EarthPulse). Optimised Zarr cubes with "
            "GeoTIFF/CSV export and tile rendering served by the same processing core."
        ),
        "conformsTo": list(STAC_API_CONFORMANCE),
        "links": links,
    }


# ------------------------------------------------------------------------- router


def _api_collection(
    files: CatalogFiles, request: Request, *, collection_id: str
) -> dict[str, Any]:
    """The collection as the API presents it.

    The static file's links are *relative to the catalog directory*
    (``collection.json``, ``catalog.json``). Served from ``/collections/{id}`` those
    would resolve to the wrong place, so the API rewrites them to absolute API URLs and
    adds the ``items`` relation the Collections conformance class requires.
    """
    root = _stac_root(request)
    collection = dict(files.collection)
    title = collection.get("title") or collection_id
    collection["links"] = [
        {
            "rel": "self",
            "type": "application/json",
            "href": f"{root}/collections/{collection_id}",
            "title": title,
        },
        {
            "rel": "root",
            "type": "application/json",
            "href": root,
            "title": "GeoAICubes STAC API",
        },
        {
            "rel": "parent",
            "type": "application/json",
            "href": root,
            "title": "GeoAICubes STAC API",
        },
        {
            "rel": "items",
            "type": GEOJSON,
            "href": f"{root}/collections/{collection_id}/items",
            "title": f"Items in {title}",
        },
    ]
    return collection


def _api_item(
    files: CatalogFiles, request: Request, *, item: dict[str, Any], collection_id: str
) -> dict[str, Any]:
    """The item as the API presents it: navigation links rewritten for this route.

    The tile (``xyz``) and asset links are left untouched - they are the data-access
    contract - and so is everything under ``properties``. Only the catalog-navigation
    links change, because the static ones are relative to the catalog directory.
    """
    root = _stac_root(request)
    item_id = item["id"]
    rewritten = {
        "self": f"{root}/collections/{collection_id}/items/{item_id}",
        "root": root,
        "parent": f"{root}/collections/{collection_id}",
        "collection": f"{root}/collections/{collection_id}",
    }
    document = dict(item)
    links: list[dict[str, Any]] = []
    for link in item.get("links", []):
        rel = link.get("rel")
        if rel in rewritten:
            links.append({**link, "href": rewritten[rel]})
        else:
            links.append(link)
    document["links"] = links
    return document


def build_router(files: CatalogFiles) -> APIRouter:
    """STAC API routes, mounted at ``/api/v1/stac``.

    Route order matters: these are registered *before* the static mount, so the API
    endpoints win and everything else (``catalog.json``, ``items/*.json``) still comes
    from the files.
    """
    router = APIRouter(tags=["stac"])

    def _guard() -> CatalogFiles:
        if not files.available:
            raise HTTPException(
                status_code=503,
                detail=(
                    "no STAC catalog built; run `geoaicubes stac build` to create one"
                ),
            )
        return files

    # Both spellings: a client typing the directory URL must not get a 404, and clients
    # disagree about whether the root ends in a slash.
    @router.get("/", include_in_schema=False)
    @router.get("", include_in_schema=False)
    def stac_landing(request: Request) -> dict[str, Any]:
        return landing_page(_guard(), request)

    @router.get("/conformance", summary="Conformance classes this API implements")
    def stac_conformance() -> dict[str, Any]:
        return {"conformsTo": list(STAC_API_CONFORMANCE)}

    @router.get("/collections", summary="List collections")
    def stac_collections(request: Request) -> dict[str, Any]:
        catalog = _guard()
        collection = _api_collection(
            catalog, request, collection_id=catalog.collection_id
        )
        return {
            "collections": [collection],
            "links": [
                {
                    "rel": "self",
                    "type": "application/json",
                    "href": f"{_stac_root(request)}/collections",
                    "title": "Collections",
                },
                {
                    "rel": "root",
                    "type": "application/json",
                    "href": _stac_root(request),
                    "title": "GeoAICubes STAC API",
                },
            ],
        }

    @router.get("/collections/{collection_id}", summary="One collection")
    def stac_collection(collection_id: str, request: Request) -> dict[str, Any]:
        catalog = _guard()
        if collection_id != catalog.collection_id:
            raise HTTPException(
                status_code=404, detail=f"Unknown collection: {collection_id}"
            )
        return _api_collection(catalog, request, collection_id=collection_id)

    @router.get("/collections/{collection_id}/items", summary="Items in a collection")
    def stac_items(collection_id: str, request: Request, limit: int | None = None):
        catalog = _guard()
        if collection_id != catalog.collection_id:
            raise HTTPException(
                status_code=404, detail=f"Unknown collection: {collection_id}"
            )
        features = [
            _api_item(catalog, request, item=item, collection_id=collection_id)
            for item in catalog.items.values()
        ]
        if limit is not None:
            if limit < 1:
                raise HTTPException(status_code=400, detail="limit must be >= 1")
            features = features[:limit]
        return JSONResponse(
            content={
                "type": "FeatureCollection",
                "features": features,
                "numberMatched": len(catalog.items),
                "numberReturned": len(features),
                "links": [],
            },
            media_type=GEOJSON,
        )

    @router.get(
        "/collections/{collection_id}/items/{item_id}",
        summary="One item",
    )
    def stac_item(collection_id: str, item_id: str, request: Request):
        catalog = _guard()
        if collection_id != catalog.collection_id:
            raise HTTPException(
                status_code=404, detail=f"Unknown collection: {collection_id}"
            )
        document = catalog.item(item_id)
        if document is None:
            raise HTTPException(status_code=404, detail=f"Unknown item: {item_id}")
        return JSONResponse(
            content=_api_item(
                catalog, request, item=document, collection_id=collection_id
            ),
            media_type=GEOJSON,
        )

    @router.get(
        "/api",
        include_in_schema=False,
        summary="OpenAPI description of the STAC API",
    )
    def stac_service_desc() -> JSONResponse:
        """``service-desc``: the machine-readable service description.

        Scoped to this router, so the advertised paths are the STAC ones rather than
        every route the demo API happens to expose.
        """
        schema = get_openapi(
            title="GeoAICubes STAC API",
            version="1.0.0",
            description="STAC API (Core + Collections) over the GeoAICubes catalog.",
            routes=router.routes,
        )
        return JSONResponse(content=schema, media_type=OPENAPI_MEDIA_TYPE)

    @router.get(
        "/api.html",
        include_in_schema=False,
        summary="Human-readable API documentation",
    )
    def stac_service_doc(request: Request) -> HTMLResponse:
        """``service-doc``: Swagger UI over :func:`stac_service_desc`."""
        return get_swagger_ui_html(
            openapi_url=f"{_stac_root(request)}/api",
            title="GeoAICubes STAC API",
        )

    return router


def mount_stac_api(app: FastAPI, files: CatalogFiles) -> APIRouter:
    """Register the STAC API routes above the static catalog mount."""
    router = build_router(files)
    app.include_router(router, prefix="/api/v1/stac")
    return router


__all__ = [
    "STAC_API_CONFORMANCE",
    "CatalogFiles",
    "build_router",
    "landing_page",
    "mount_stac_api",
]
