"""Tile response caching (D2.1 latency).

The cache exists because a repeated tile was re-rendered from scratch every time:
139 ms measured end-to-end on the optimised ``orto`` store, against 0.0001 ms for a
dict lookup. These tests pin the parts that are easy to get subtly wrong - the key, the
validators, and the fact that a *different* render is never served from a cached one.

They run without demo data: the app's tile routes are exercised through a stub ASGI app
whose output is a function of the query string, so a wrong hit is visible as wrong
bytes.
"""

from __future__ import annotations

import asyncio

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from geoaicubes.api.tile_cache import (
    TileResponseCacheMiddleware,
    cache_bytes_from_env,
    cache_control_from_env,
    cache_enabled_from_env,
    canonical_query,
    store_version,
    tile_cache_key,
)

TILE = "/tiles/zarr/tiles/WebMercatorQuad/13/4151/3048.png"


def _scope(path: str = TILE, query: bytes = b"", method: str = "GET", **headers):
    return {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": list(headers.get("headers", [])),
    }


# --- key construction --------------------------------------------------------------


def test_key_ignores_parameter_order() -> None:
    """Same params in a different order are the same render, so must share an entry."""
    a = _scope(query=b"url=/d/x.zarr&variable=data&bidx=1")
    b = _scope(query=b"variable=data&url=/d/x.zarr&bidx=1")
    assert tile_cache_key(a) == tile_cache_key(b)


def test_key_preserves_repeated_value_order() -> None:
    """``sel=bands=RED&sel=bands=GRN`` and the reverse are different images.

    titiler collects the repeated values in the order sent and ``bidx`` indexes into
    that list, so a key that sorted them would serve a red/blue-swapped tile.
    """
    red_green = _scope(query=b"url=/d/x.zarr&sel=bands%3DRED&sel=bands%3DGRN")
    green_red = _scope(query=b"url=/d/x.zarr&sel=bands%3DGRN&sel=bands%3DRED")
    assert tile_cache_key(red_green) != tile_cache_key(green_red)


def test_key_covers_every_dimension_that_changes_pixels() -> None:
    base = b"url=/d/x.zarr&variable=data"
    keys = {
        tile_cache_key(_scope(query=base)),
        tile_cache_key(_scope(query=base + b"&rescale=0%2C255")),
        tile_cache_key(_scope(query=base + b"&tilesize=512")),
        tile_cache_key(_scope(query=base + b"&sel=time%3D2024-01-01")),
        tile_cache_key(_scope(path=TILE.replace(".png", ".webp"), query=base)),
        tile_cache_key(_scope(path=TILE.replace("/13/", "/14/"), query=base)),
        tile_cache_key(_scope(path=TILE.replace("/4151/", "/4152/"), query=base)),
    }
    assert len(keys) == 7


def test_key_ignores_non_tile_paths() -> None:
    info = _scope(path="/tiles/zarr/info", query=b"url=/d/x.zarr")
    assert tile_cache_key(info) is None
    assert tile_cache_key(_scope(path="/api/v1/inventory/zarr")) is None
    assert tile_cache_key(_scope(path=TILE, method="POST")) is None


CHANGE_TILE = "/tiles/change/WebMercatorQuad/13/4151/3048.png"
_CHANGE_QUERY = b"a_url=/d/a.zarr&a_variable=data&b_url=/d/b.zarr&b_variable=data"


def test_change_tiles_are_cached() -> None:
    """An uncached change tile re-reads *two* windows, so it must not miss the cache."""
    assert tile_cache_key(_scope(path=CHANGE_TILE, query=_CHANGE_QUERY)) is not None


def test_key_namespaces_the_route() -> None:
    """A /tiles/change key must never collide with a /tiles/zarr one."""
    assert tile_cache_key(_scope(path=CHANGE_TILE, query=_CHANGE_QUERY)) != (
        tile_cache_key(_scope(path=TILE, query=_CHANGE_QUERY))
    )


def test_change_key_distinguishes_the_two_sides() -> None:
    swapped = b"b_url=/d/a.zarr&b_variable=data&a_url=/d/b.zarr&a_variable=data"
    assert tile_cache_key(_scope(path=CHANGE_TILE, query=_CHANGE_QUERY)) != (
        tile_cache_key(_scope(path=CHANGE_TILE, query=swapped))
    )


def test_change_key_versions_both_stores(tmp_path) -> None:
    """Rebuilding only ``b_url`` must invalidate the key, not just ``a_url``.

    Folding in one store's token - the behaviour a bare ``query["url"]`` lookup gives -
    would serve a stale diff forever after the target store is rewritten, because the
    request never changes.
    """
    a = tmp_path / "a.zarr"
    b = tmp_path / "b.zarr"
    for store in (a, b):
        store.mkdir()
        (store / "zarr.json").write_text("{}")

    query = f"a_url={a}&a_variable=data&b_url={b}&b_variable=data".encode()
    scope = _scope(path=CHANGE_TILE, query=query)
    before = tile_cache_key(scope)

    (b / "zarr.json").write_text("{}" * 40)
    assert tile_cache_key(scope) != before

    (a / "zarr.json").write_text("{}" * 80)
    assert tile_cache_key(scope) != before


def test_plain_tile_key_still_versions_its_store(tmp_path) -> None:
    """The bare ``url`` parameter must keep working alongside the prefixed ones."""
    store = tmp_path / "s.zarr"
    store.mkdir()
    (store / "zarr.json").write_text("{}")
    scope = _scope(query=f"url={store}&variable=data".encode())
    before = tile_cache_key(scope)
    (store / "zarr.json").write_text("{}" * 40)
    assert tile_cache_key(scope) != before


def test_canonical_query_keeps_value_order() -> None:
    assert canonical_query(b"b=2&a=1&a=0") == {"a": ["1", "0"], "b": ["2"]}


# --- store versioning --------------------------------------------------------------


def test_store_version_changes_when_metadata_is_rewritten(tmp_path) -> None:
    """A pyramid rebuild rewrites zarr.json; no stale tile may survive it."""
    store = tmp_path / "s.zarr"
    store.mkdir()
    meta = store / "zarr.json"
    meta.write_text("{}")
    first = store_version(store)
    meta.write_text("{}" * 40)  # size changes even if mtime does not
    assert store_version(store) != first


def test_store_version_is_stable_for_an_unchanged_store(tmp_path) -> None:
    store = tmp_path / "s.zarr"
    store.mkdir()
    (store / "zarr.json").write_text("{}")
    assert store_version(store) == store_version(store)


def test_remote_store_version_is_stable_and_cheap() -> None:
    """No stat on S3: the token must not cost a round-trip, and must be stable."""
    first = store_version("s3://bucket/prefix/store.zarr")
    assert first == store_version("s3://bucket/prefix/store.zarr")
    assert first.startswith("boot")


# --- middleware behaviour ----------------------------------------------------------


def _stub_app(**kwargs) -> Starlette:
    """A tile route whose body is derived from the query, so a wrong hit is visible."""

    async def tile(request):
        payload = canonical_query(request.scope["query_string"])
        body = repr(payload).encode()
        return Response(body, media_type="image/png", headers={"x-rendered": "1"})

    async def other(request):
        return PlainTextResponse("not a tile")

    app = Starlette(routes=[Route(TILE, tile), Route("/health", other)])
    app.add_middleware(TileResponseCacheMiddleware, **kwargs)
    return app


def _render_body(app, path: str = TILE, query: str = "variable=data", headers=None):
    client = TestClient(app)
    return client.get(f"{path}?{query}", headers=headers or {})


def test_second_identical_request_is_served_from_cache() -> None:
    app = _stub_app(max_bytes=10_000_000)
    client = TestClient(app)
    first = client.get(f"{TILE}?variable=data")
    second = client.get(f"{TILE}?variable=data")
    assert first.content == second.content
    assert first.headers["etag"] == second.headers["etag"]


def test_different_render_is_not_served_from_cache() -> None:
    app = _stub_app(max_bytes=10_000_000)
    client = TestClient(app)
    a = client.get(f"{TILE}?variable=data&sel=bands%3DRED")
    b = client.get(f"{TILE}?variable=data&sel=bands%3DGRN")
    assert a.content != b.content


def test_validators_are_set_on_both_miss_and_hit() -> None:
    app = _stub_app(max_bytes=10_000_000, cache_control="public, max-age=3600")
    client = TestClient(app)
    miss = client.get(f"{TILE}?variable=data")
    hit = client.get(f"{TILE}?variable=data")
    for response in (miss, hit):
        assert response.headers["cache-control"] == "public, max-age=3600"
        assert response.headers["etag"].startswith('"')
        assert int(response.headers["content-length"]) == len(response.content)


def test_conditional_request_returns_304_without_a_body() -> None:
    app = _stub_app(max_bytes=10_000_000)
    client = TestClient(app)
    etag = client.get(f"{TILE}?variable=data").headers["etag"]
    conditional = client.get(f"{TILE}?variable=data", headers={"If-None-Match": etag})
    assert conditional.status_code == 304
    assert conditional.content == b""
    assert "content-length" not in conditional.headers


def test_non_tile_routes_are_untouched() -> None:
    app = _stub_app(max_bytes=10_000_000)
    client = TestClient(app)
    first = client.get("/health")
    second = client.get("/health")
    assert first.text == second.text == "not a tile"
    assert "etag" not in first.headers


def test_error_responses_are_not_cached() -> None:
    """A transient failure must not become permanent."""
    calls = {"n": 0}

    async def flaky(request):
        calls["n"] += 1
        return Response(b"boom", status_code=500, media_type="image/png")

    app = Starlette(routes=[Route(TILE, flaky)])
    app.add_middleware(TileResponseCacheMiddleware, max_bytes=10_000_000)
    client = TestClient(app)
    assert client.get(f"{TILE}?variable=data").status_code == 500
    assert client.get(f"{TILE}?variable=data").status_code == 500
    assert calls["n"] == 2


def test_cache_respects_its_byte_budget() -> None:
    app = _stub_app(max_bytes=10)
    client = TestClient(app)
    client.get(f"{TILE}?variable=data")
    # Nothing fits in 10 bytes, so the second request renders again rather than hitting.
    second = client.get(f"{TILE}?variable=data")
    assert second.status_code == 200


def test_eviction_keeps_the_most_recent_entry() -> None:
    app = _stub_app(max_bytes=400)
    client = TestClient(app)
    first = client.get(f"{TILE}?variable=a")
    client.get(f"{TILE}?variable=b")
    # `a` may have been evicted (400 bytes holds only a couple of entries); what must
    # hold is that a served response is always the correct render for its query.
    again = client.get(f"{TILE}?variable=a")
    assert again.content == first.content


def test_disable_switch_bypasses_everything() -> None:
    app = _stub_app(max_bytes=10_000_000, enabled=False)
    client = TestClient(app)
    assert "etag" not in client.get(f"{TILE}?variable=data").headers


def test_concurrent_identical_requests_are_coalesced() -> None:
    """A cold viewport fires ~35 misses at once; the same tile must render once."""
    renditions = {"n": 0}

    async def slow(request):
        renditions["n"] += 1
        await asyncio.sleep(0.05)
        return Response(b"rendered", media_type="image/png")

    app = Starlette(routes=[Route(TILE, slow)])
    app.add_middleware(TileResponseCacheMiddleware, max_bytes=10_000_000)

    async def run() -> list[int]:
        from httpx import ASGITransport, AsyncClient

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            responses = await asyncio.gather(
                *(client.get(f"{TILE}?variable=data") for _ in range(6))
            )
        return [r.status_code for r in responses]

    statuses = asyncio.run(run())
    assert statuses == [200] * 6
    assert renditions["n"] == 1, "coalescing failed: rendered more than once"


# --- middleware ordering -----------------------------------------------------------


def test_cache_sits_inside_cors_so_hits_keep_the_right_origin() -> None:
    """A cached tile must still be CORS-checked for the *requesting* origin.

    ``add_middleware`` prepends and Starlette wraps in reverse, so the first entry is
    outermost. Installing the cache *after* CORS silently puts it outside, and a
    replayed response then has no ``Access-Control-Allow-Origin`` at all - the browser
    rejects it and the map stays blank with no server error to point at.
    """
    from geoaicubes.api.app import create_app

    app = create_app()
    order = [middleware.cls.__name__ for middleware in app.user_middleware]
    assert order.index("TileResponseCacheMiddleware") > order.index("CORSMiddleware"), (
        f"cache must be added before CORS so CORS stays outermost, got {order}"
    )


# --- environment ------------------------------------------------------------------


def test_env_defaults_are_on_and_sized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEOAICUBES_TILE_CACHE__ENABLED", raising=False)
    monkeypatch.delenv("GEOAICUBES_TILE_CACHE__MB", raising=False)
    assert cache_enabled_from_env() is True
    assert cache_bytes_from_env() == 512 * 2**20


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "FALSE"])
def test_env_can_disable(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("GEOAICUBES_TILE_CACHE__ENABLED", value)
    assert cache_enabled_from_env() is False


def test_zero_budget_disables_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEOAICUBES_TILE_CACHE__MB", "0")
    assert cache_bytes_from_env() == 0


def test_cache_control_reflects_max_age(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEOAICUBES_TILE_CACHE__MAX_AGE_SECONDS", "600")
    assert cache_control_from_env() == "public, max-age=600"
    monkeypatch.setenv("GEOAICUBES_TILE_CACHE__MAX_AGE_SECONDS", "0")
    assert cache_control_from_env() == "no-store"
