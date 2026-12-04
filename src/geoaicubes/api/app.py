"""FastAPI application factory."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from geoaicubes import __version__
from geoaicubes.api.change_tiles import router as change_tiles_router
from geoaicubes.api.routes import health, inventory
from geoaicubes.api.stac_api import CatalogFiles, mount_stac_api
from geoaicubes.api.stac_static import mount_data, mount_stac
from geoaicubes.api.tile_cache import install_tile_cache
from geoaicubes.api.tiles import mount_zarr_tiler
from geoaicubes.io.s3 import apply_s3_env
from geoaicubes.logging_config import configure_logging

logger = logging.getLogger(__name__)

_DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    # The hosted STAC Browser most people reach for when checking a catalog by URL.
    # A STAC catalog is meant to be opened by third-party clients, so this belongs in
    # the defaults rather than being something every deploy has to discover via a
    # silent preflight failure.
    "https://planetlabs.github.io",
)


def cors_allow_origins() -> list[str]:
    """Allowed browser origins for CORS.

    ``GEOAICUBES_CORS_ORIGINS`` adds deploy-specific origins (Compose, staging).
    Local dev defaults (``localhost`` and ``127.0.0.1`` on viewer ports) are always
    included too — Vite shows both URLs and they are different origins to the browser.
    """
    raw = os.environ.get("GEOAICUBES_CORS_ORIGINS", "").strip()
    from_env = (
        [part.strip() for part in raw.split(",") if part.strip()] if raw else []
    )
    if not from_env:
        return list(_DEFAULT_CORS_ORIGINS)
    seen: set[str] = set()
    merged: list[str] = []
    for origin in (*from_env, *_DEFAULT_CORS_ORIGINS):
        if origin not in seen:
            seen.add(origin)
            merged.append(origin)
    return merged


def _serve_stac_api() -> bool:
    """Whether the interactive STAC API layer is enabled.

    Defaults to true: a directory URL that 404s is a poor experience, and the landing
    page costs nothing to serve. Set ``GEOAICUBES_STAC__API=false`` to publish the
    files only, which is what a pure "static catalog on a CDN" deployment wants.
    """
    raw = os.environ.get("GEOAICUBES_STAC__API", "").strip().lower()
    return raw not in {"0", "false", "no"}


@asynccontextmanager
async def _lifespan(app: FastAPI):
    configure_logging()
    apply_s3_env()
    logger.info("GeoAICubes API ready")
    yield


def create_app(**kwargs: Any) -> FastAPI:
    app = FastAPI(
        title="GeoAICubes API",
        description="EarthPulse demo API.",
        version=__version__,
        lifespan=kwargs.pop("lifespan", _lifespan),
        **kwargs,
    )

    # Tile cache first, CORS second: ``add_middleware`` *prepends*, and Starlette wraps
    # the stack so that the first entry ends up outermost. Adding CORS last therefore
    # puts it outside the cache, which is required - a replayed tile must get its
    # ``Access-Control-Allow-Origin`` from CORS for the *requesting* origin rather than
    # replaying one stored for a different origin. The cache also sets
    # ``Cache-Control``/``ETag`` so the browser can skip the request on a repeat.
    install_tile_cache(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_allow_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(inventory.router, prefix="/api/v1")
    mount_zarr_tiler(app)
    # A sibling of /tiles/zarr, not a route inside it: TilerFactory owns
    # /tiles/zarr/tiles/{tms}/{z}/{x}/{y} and a literal segment there would depend on
    # matching order.
    app.include_router(change_tiles_router)
    mount_data(app)

    # The STAC API routes are registered before the static mount so the landing page,
    # /conformance and /collections win; everything else (catalog.json, items/*.json)
    # still comes from the committed files.
    files = CatalogFiles()
    mount_stac_api(app, files)
    mount_stac(app, files=files, serve_api=_serve_stac_api())
    return app
