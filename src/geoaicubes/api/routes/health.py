"""Liveness probe."""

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
