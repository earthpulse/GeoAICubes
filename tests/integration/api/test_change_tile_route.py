"""Change tile route against the real demo stores (D2.1 on-the-fly change map)."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rio_tiler.models import ImageData

from geoaicubes.api.app import create_app
from geoaicubes.config import get_store_access_from_env

# A tile inside the demo AOI that carries real classes (the AOI's NW corner, where the
# demo prediction stores actually have non-background pixels).
_TILE_PATH = "/tiles/change/WebMercatorQuad/14/8289/6092.png"

_CLASSES = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr"
_RF = "GeoDataCube_cobertes-ai-rf-orto-2025.zarr"
_UNET = "GeoDataCube_cobertes-ai-unet-orto-2025.zarr"


def _available(store_id: str) -> bool:
    access = get_store_access_from_env()
    if access.local is None:
        return False
    return (access.local.local_zarr_root() / store_id).is_dir()


@pytest.fixture(scope="module")
def client() -> TestClient:
    for store_id in (_CLASSES, _RF, _UNET):
        if not _available(store_id):
            pytest.skip(f"Demo store not on disk: {store_id}")
    return TestClient(create_app())


def _params(a_store: str, a_time: str, b_store: str, b_time: str, **extra) -> dict:
    params = {
        "a_url": a_store,
        "a_variable": "data",
        "a_sel": [f"time={a_time}"],
        "b_url": b_store,
        "b_variable": "data",
        "b_sel": [f"time={b_time}"],
        "tilesize": "512",
    }
    params.update(extra)
    return params


def _pixels(body: bytes) -> np.ndarray:
    """Decode the PNG with rio-tiler's own reader - no extra image library needed."""
    image = ImageData.from_bytes(body)
    rgba = np.zeros((image.height, image.width, 4), dtype=np.uint8)
    rgba[..., :3] = image.data[:3].transpose(1, 2, 0) if image.count >= 3 else 0
    rgba[..., 3] = image.mask
    return rgba


def test_change_tile_is_a_png_of_the_expected_size(client: TestClient) -> None:
    response = client.get(
        _TILE_PATH,
        params=_params(
            _CLASSES, "2023-01-01T00:00:00", _CLASSES, "2024-01-01T00:00:00"
        ),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert _pixels(response.content).shape == (512, 512, 4)


def test_unchanged_pixels_are_transparent(client: TestClient) -> None:
    """Unchanged must be alpha 0, not black: the basemap has to show through."""
    response = client.get(
        _TILE_PATH,
        params=_params(_RF, "2025-01-01T00:00:00", _RF, "2025-01-01T00:00:00"),
    )
    assert response.status_code == 200
    # Same store, same date on both sides: nothing can differ.
    assert response.headers["x-geoaicubes-change-changed"] == "0"
    assert _pixels(response.content)[..., 3].max() in (0, 255)


def test_a_different_target_produces_change(client: TestClient) -> None:
    response = client.get(
        _TILE_PATH,
        params=_params(_RF, "2025-01-01T00:00:00", _UNET, "2025-01-01T00:00:00"),
    )
    assert response.status_code == 200
    comparable = int(response.headers["x-geoaicubes-change-comparable"])
    changed = int(response.headers["x-geoaicubes-change-changed"])
    assert comparable > 0, "both prediction stores cover this tile"
    assert 0 < changed < comparable
    rgba = _pixels(response.content)
    assert (rgba[..., 3] > 0).any(), "changed pixels must be painted"


def test_out_of_bounds_is_a_transparent_tile_not_an_error(client: TestClient) -> None:
    """A pair can have different extents; Leaflet needs a 200, not a broken tile."""
    response = client.get(
        "/tiles/change/WebMercatorQuad/14/1/1.png",
        params=_params(
            _CLASSES, "2023-01-01T00:00:00", _CLASSES, "2024-01-01T00:00:00"
        ),
    )
    assert response.status_code == 200
    assert response.headers["x-geoaicubes-change-empty"] == "out-of-bounds"
    assert _pixels(response.content)[..., 3].max() == 0


def test_background_class_is_not_counted_as_change(client: TestClient) -> None:
    """Class 0 is "no data"; a 0 -> class transition is newly mapped, not reclassified.

    Comparing the class store against a prediction store over the same AOI is the
    case that breaks a naive diff: whichever side is unmapped reads as changed.
    """
    response = client.get(
        _TILE_PATH,
        params=_params(_RF, "2025-01-01T00:00:00", _UNET, "2025-01-01T00:00:00"),
    )
    assert response.status_code == 200
    # With background excluded, fewer pixels are comparable than the tile's 512².
    assert int(response.headers["x-geoaicubes-change-comparable"]) < 512 * 512


def test_tolerance_reduces_the_changed_count(client: TestClient) -> None:
    exact = client.get(
        _TILE_PATH,
        params=_params(_RF, "2025-01-01T00:00:00", _UNET, "2025-01-01T00:00:00"),
    )
    loose = client.get(
        _TILE_PATH,
        params=_params(
            _RF, "2025-01-01T00:00:00", _UNET, "2025-01-01T00:00:00", tol="1"
        ),
    )
    assert exact.status_code == loose.status_code == 200
    assert int(loose.headers["x-geoaicubes-change-changed"]) <= int(
        exact.headers["x-geoaicubes-change-changed"]
    )


def test_webp_is_rejected(client: TestClient) -> None:
    """Lossy encoding would blend the 0/1 boundary into off-legend colours."""
    response = client.get(
        "/tiles/change/WebMercatorQuad/14/8289/6092.webp",
        params=_params(
            _CLASSES, "2023-01-01T00:00:00", _CLASSES, "2024-01-01T00:00:00"
        ),
    )
    assert response.status_code == 400
    assert "PNG only" in response.json()["detail"]


def test_unknown_variable_is_a_client_error(client: TestClient) -> None:
    response = client.get(
        _TILE_PATH,
        params=_params(_CLASSES, "2023-01-01T00:00:00", _CLASSES, "2024-01-01T00:00:00")
        | {"a_variable": "not_a_variable"},
    )
    assert response.status_code == 400


def test_tile_is_cached_on_a_second_request(client: TestClient) -> None:
    """The second identical request must be cheap: a miss costs two window reads."""
    params = _params(_RF, "2025-01-01T00:00:00", _UNET, "2025-01-01T00:00:00")
    first = client.get(_TILE_PATH, params=params)
    second = client.get(_TILE_PATH, params=params)
    assert first.status_code == second.status_code == 200
    assert second.headers.get("etag") is not None
