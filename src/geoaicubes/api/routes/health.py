"""Liveness probe and cache diagnostics."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from geoaicubes import __version__

router = APIRouter(tags=["health"])


@router.get("/")
def root() -> dict[str, Any]:
    """Landing page when opening the API base URL in a browser."""
    return {
        "service": "geoaicubes-api",
        "version": __version__,
        "health": "/health",
        "docs": "/docs",
        "inventory": "/api/v1/inventory/zarr",
        "stac": "/api/v1/stac",
    }


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "geoaicubes-api",
        "version": __version__,
    }


@router.get("/health/cache")
def cache_health() -> dict[str, Any]:
    """Tile response cache counters for this process.

    Exists because the cache is otherwise invisible: a hit and a miss look identical
    over the wire, so without a counter there is no way to tell whether the middleware
    is doing anything at all - which is exactly how the earlier, unwired attempts at
    tile optimisation looked fine and did nothing.
    """
    from geoaicubes.api.tile_cache import installed_tile_cache

    cache = installed_tile_cache()
    if cache is None:
        return {"enabled": False, "detail": "tile response cache not installed"}
    return {"enabled": True, **cache.stats()}
