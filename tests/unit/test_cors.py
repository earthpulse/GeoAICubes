"""CORS origin policy for the API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from geoaicubes.api.app import cors_allow_origins, create_app


def test_cors_merges_compose_origins_with_localhost_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "GEOAICUBES_CORS_ORIGINS",
        "http://localhost:5173,https://planetlabs.github.io",
    )
    origins = cors_allow_origins()
    assert "http://localhost:5173" in origins
    assert "http://127.0.0.1:5173" in origins
    assert "https://planetlabs.github.io" in origins


def test_inventory_reflects_cors_for_127(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "GEOAICUBES_CORS_ORIGINS",
        "http://localhost:5173",
    )
    client = TestClient(create_app())
    response = client.get(
        "/api/v1/inventory/zarr",
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert response.status_code == 200
    assert (
        response.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
    )
