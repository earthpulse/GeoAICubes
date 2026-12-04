"""Serve a repeated tile from memory instead of re-rendering it (D2.1 latency).

Measured on the optimised ``orto`` store through the real ``LevelAwareReader`` path,
one warm 512 px tile:

    read + reproject     61 ms
    PNG encode           29 ms   -> 170 KiB
    total               ~90 ms   (139 ms measured end-to-end over HTTP)

Panning back to a viewport already seen, toggling a layer, stepping time forwards and
back, or changing a band and changing it back all re-render tiles that were just
produced. A cache turns that into a lookup (measured 0.0001 ms).

Three details each of which silently breaks a naive cache:

**The key is parsed, not the raw URL.** Two requests that render identical pixels can
emit their query string in different orders (``defaults.sel`` is insertion-ordered and
``colormap`` is a JSON blob). Hashing ``scope["query_string"]`` therefore misses almost
always. This module canonicalises the query first.

**Repeated values keep their order.** ``sel=bands=RED&sel=bands=GRN`` and the reverse
are *different* images: titiler collects the values in the order sent and ``bidx``
indexes into that list, so sorting them would serve a red/blue-swapped tile. Only the
parameter *names* are sorted.

**A store can be rewritten in place.** ``geoaicubes optimise`` writes new ``overviews/``
groups into the same path, so a key without a version serves stale pixels after a
rebuild - forever, since the request never changes. :func:`store_version` folds a cheap
validator into the key.

Design notes
------------
* Middleware, not a route change. titiler's tile endpoint is a closure created at
  factory time; wrapping the ASGI app leaves titiler untouched and keeps one place
  where caching is decided.
* Only ``GET`` under the tile mount whose path parses as ``.../{z}/{x}/{y}.{ext}`` is
  considered, so ``/info`` and ``/tilejson.json`` pass straight through.
* Only a ``200`` with an ``image/*`` body is stored: caching a 500 or a blank tile would
  make a transient failure permanent.
* Single-flight. A cold 1920x1080 viewport is ~35 requests that all miss at once;
  without coalescing the same tile is rendered two or more times concurrently.
* Placement matters. This must sit *inside* ``CORSMiddleware`` so replayed responses
  carry whatever ``Access-Control-Allow-Origin`` matches the current origin, and
  outside any middleware that sets headers we want to capture.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from geoaicubes.api.tiles import resolve_tile_target

logger = logging.getLogger(__name__)

#: ``/tiles/zarr/tiles/{tileMatrixSetId}/{z}/{x}/{y}[.{format}]``.
#: Parsed here rather than read from ``scope["path_params"]``: middleware runs outside
#: the router, so path params are not populated yet.
_TILE_PATH = re.compile(
    r"^/tiles/zarr/tiles/(?P<tms>[^/]+)/(?P<z>\d+)/(?P<x>\d+)/(?P<y>\d+)"
    r"(?:\.(?P<ext>[A-Za-z0-9]+))?/?$"
)

#: ``/tiles/change/{tileMatrixSetId}/{z}/{x}/{y}[.{format}]`` - the two-source diff.
#: Cached on the same terms as a normal tile, and worth more: one miss reads *two*
#: windows, so an uncached change layer would be twice the cost of an uncached layer.
_CHANGE_PATH = re.compile(
    r"^/tiles/change/(?P<tms>[^/]+)/(?P<z>\d+)/(?P<x>\d+)/(?P<y>\d+)"
    r"(?:\.(?P<ext>[A-Za-z0-9]+))?/?$"
)

#: Headers that must not be replayed from a stored response.
#:
#: ``date``/``server``/``transfer-encoding`` describe *this* connection, not the image;
#: ``vary`` and the CORS headers are added per-origin by the middleware above us, and
#: replaying a stored ``access-control-allow-origin`` would let one origin's response
#: be served to another. ``content-length`` is recomputed on replay, and
#: ``etag``/``cache-control`` are set from this module's own policy.
_UNSTORED_HEADERS = frozenset(
    {
        b"date",
        b"server",
        b"vary",
        b"connection",
        b"keep-alive",
        b"transfer-encoding",
        b"content-length",
        b"etag",
        b"cache-control",
        b"access-control-allow-origin",
        b"access-control-allow-credentials",
        b"access-control-expose-headers",
    }
)

_DEFAULT_MB = 512
_DEFAULT_MAX_AGE_S = 86400

#: Most recently constructed middleware, for the diagnostics endpoint.
#:
#: Starlette instantiates middleware while building the stack (at startup, or on the
#: first request), so the counters live on an instance the app factory never sees.
#: Registration in ``__init__`` is the simplest honest way to reach it, and a process
#: that builds two stacks is a test harness rather than a deployment.
_INSTALLED: TileResponseCacheMiddleware | None = None


def cache_enabled_from_env() -> bool:
    """``GEOAICUBES_TILE_CACHE__ENABLED``; on unless explicitly disabled."""
    raw = (os.environ.get("GEOAICUBES_TILE_CACHE__ENABLED") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def cache_bytes_from_env() -> int:
    """``GEOAICUBES_TILE_CACHE__MB``, default 512 MiB.

    Sizing is by bytes, not entries, so one store's large categorical tiles cannot
    evict another's. One 256 px viewport averages 113 KiB per tile, so 512 MiB is
    roughly 3000 tiles, or 75 viewports.
    """
    raw = (os.environ.get("GEOAICUBES_TILE_CACHE__MB") or "").strip()
    if not raw:
        return _DEFAULT_MB * 2**20
    try:
        mb = float(raw)
    except ValueError:
        logger.warning("ignoring non-numeric GEOAICUBES_TILE_CACHE__MB=%r", raw)
        return _DEFAULT_MB * 2**20
    return 0 if mb <= 0 else int(mb * 2**20)


def cache_control_from_env() -> str:
    """``Cache-Control`` for tile responses (browser + intermediary caching)."""
    raw = (os.environ.get("GEOAICUBES_TILE_CACHE__MAX_AGE_SECONDS") or "").strip()
    max_age = _DEFAULT_MAX_AGE_S
    if raw:
        try:
            max_age = int(float(raw))
        except ValueError:
            logger.warning(
                "ignoring non-numeric GEOAICUBES_TILE_CACHE__MAX_AGE_SECONDS=%r", raw
            )
    if max_age <= 0:
        return "no-store"
    return f"public, max-age={max_age}"


def canonical_query(query_string: bytes | str) -> dict[str, list[str]]:
    """Query string as ``{name: [values in the order sent]}``, names sorted.

    Value order is preserved on purpose - see the module docstring. Keys are sorted so
    two requests naming the same parameters in a different order share a cache entry.
    """
    raw = (
        query_string.decode("latin-1")
        if isinstance(query_string, (bytes, bytearray))
        else query_string
    )
    grouped: dict[str, list[str]] = {}
    for key, value in parse_qsl(raw, keep_blank_values=True):
        grouped.setdefault(key, []).append(value)
    return {key: grouped[key] for key in sorted(grouped)}


#: Per-process token for stores whose version cannot be cheaply read (e.g. S3).
_BOOT_TOKEN = hashlib.blake2b(os.urandom(16), digest_size=6).hexdigest()


def store_version(target: str | Path) -> str:
    """Cheap validator for the store behind a tile request.

    Local stores: ``mtime`` + size of ``zarr.json``. Every level build ends with
    ``zarr.consolidate_metadata``, which rewrites that file, so a rebuild changes the
    token and no stale tile survives it.

    Remote stores have no cheap stat, and paying a round-trip per tile to find out
    would defeat the point of the cache. They fall back to a per-process token: a
    restart invalidates, which is the strongest guarantee available for free.
    """
    text = str(target)
    if "://" in text:
        return f"boot{_BOOT_TOKEN}"
    try:
        stat = (Path(text) / "zarr.json").stat()
    except OSError:
        return "unknown"
    # Size guards against filesystems whose mtime resolution is a whole second.
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


def tile_cache_key(scope: Scope) -> str | None:
    """Cache key for a tile request, or ``None`` when it must not be cached.

    ``None`` means "pass through untouched": a non-tile path, a non-GET method, or a
    URL that cannot be canonicalised.
    """
    if scope.get("type") != "http":
        return None
    if (scope.get("method") or "GET") != "GET":
        return None
    match = _TILE_PATH.match(scope.get("path", ""))
    if match is None:
        match = _CHANGE_PATH.match(scope.get("path", ""))
    if match is None:
        return None

    query = canonical_query(scope.get("query_string", b""))
    version = _store_versions(query)

    payload = {
        "path": scope.get("path", ""),
        "tms": match.group("tms"),
        "z": match.group("z"),
        "x": match.group("x"),
        "y": match.group("y"),
        "format": match.group("ext") or "",
        "query": query,
        "store_version": version,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.blake2b(encoded, digest_size=16).hexdigest()


def _store_versions(query: dict[str, list[str]]) -> dict[str, str]:
    """Version token per store named in the query, keyed by parameter name.

    A change tile names **two** stores (``a_url``/``b_url``). Folding in only the
    first - which is what a bare ``query["url"]`` lookup does - means an ``a_url``
    rebuild invalidates the key while a ``b_url`` rebuild does not, and the stale diff
    is served forever because the request never changes.

    Any parameter ending in ``url`` is covered, so this keeps working if the prefix
    convention grows (``c_url`` for a three-way comparison, say). Bare ``url`` (the
    ordinary tiler) is included by the same rule.
    """
    out: dict[str, str] = {}
    for name in sorted(query):
        if not name.endswith("url"):
            continue
        values = query[name]
        if not values:
            continue
        try:
            target = resolve_tile_target(values[0])
            out[name] = store_version(target)
        except Exception:
            logger.debug("could not version store for %r", values[0], exc_info=True)
            out[name] = "unknown"
    return out or {"url": "unknown"}


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> bytes:
    for key, value in headers:
        if key.lower() == name:
            return value
    return b""


def _etag_for(body: bytes) -> str:
    return '"' + hashlib.blake2b(body, digest_size=12).hexdigest() + '"'


def _if_none_match(scope: Scope, etag: str) -> bool:
    """True when the client already holds this exact entity."""
    wanted = etag.strip('"')
    for name, value in scope.get("headers", []):
        if name.lower() == b"if-none-match":
            tags = value.decode("latin-1")
            for part in tags.split(","):
                candidate = part.strip()
                if candidate == "*" or candidate.strip("W/").strip('"') == wanted:
                    return True
    return False


class _Entry:
    """One stored response."""

    __slots__ = ("body", "etag", "headers", "size", "status")

    def __init__(
        self, status: int, headers: tuple[tuple[bytes, bytes], ...], body: bytes
    ):
        self.status = status
        self.headers = headers
        self.body = body
        self.etag = _etag_for(body)
        self.size = (
            len(body) + sum(len(k) + len(v) for k, v in headers) + len(self.etag)
        )


class _ByteLRU:
    """LRU bounded by total stored bytes rather than by entry count."""

    def __init__(self, max_bytes: int) -> None:
        self._max = max(0, max_bytes)
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0

    def get(self, key: str) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is not None:
            self._entries.move_to_end(key)
        return entry

    def put(self, key: str, entry: _Entry) -> None:
        if self._max == 0 or entry.size > self._max:
            return
        existing = self._entries.pop(key, None)
        if existing is not None:
            self._bytes -= existing.size
        self._entries[key] = entry
        self._bytes += entry.size
        while self._bytes > self._max and self._entries:
            _, evicted = self._entries.popitem(last=False)
            self._bytes -= evicted.size

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._entries),
            "bytes": self._bytes,
            "max_bytes": self._max,
        }


class TileResponseCacheMiddleware:
    """Byte-bounded, single-flight cache of encoded tile responses.

    Replays stored bytes with ``ETag`` and ``Cache-Control`` so the browser can
    revalidate for free, and answers ``If-None-Match`` with ``304``.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = _DEFAULT_MB * 2**20,
        enabled: bool = True,
        cache_control: str = f"public, max-age={_DEFAULT_MAX_AGE_S}",
    ) -> None:
        global _INSTALLED
        self.app = app
        self.enabled = enabled
        self.cache_control = cache_control
        self._cache = _ByteLRU(max_bytes)
        self._inflight: dict[str, asyncio.Future[_Entry | None]] = {}
        self.hits = 0
        self.misses = 0
        self.not_modified = 0
        if enabled:
            _INSTALLED = self

    # -- ASGI ------------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        key = tile_cache_key(scope) if self.enabled else None
        if key is None:
            await self.app(scope, receive, send)
            return

        stored = self._cache.get(key)
        if stored is not None:
            self.hits += 1
            await self._replay(send, scope, stored)
            return

        leader = self._inflight.get(key)
        if leader is not None:
            # Another request for this exact tile is already rendering. Wait for it
            # instead of duplicating the work, then serve from its result.
            try:
                stored = await asyncio.shield(leader)
            except Exception:
                logger.debug(
                    "coalesced tile request failed; rendering directly", exc_info=True
                )
                stored = None
            if stored is not None:
                self.hits += 1
                await self._replay(send, scope, stored)
                return
            await self.app(scope, receive, send)
            return

        self.misses += 1
        await self._render_as_leader(key, scope, receive, send)

    # -- internals -------------------------------------------------------------

    async def _render_as_leader(
        self, key: str, scope: Scope, receive: Receive, send: Send
    ) -> None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[_Entry | None] = loop.create_future()
        self._inflight[key] = future

        captured: dict[str, Any] = {"status": 0, "headers": [], "chunks": []}

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                captured["status"] = int(message["status"])
                captured["headers"] = list(message.get("headers") or [])
            elif message["type"] == "http.response.body":
                captured["chunks"].append(bytes(message.get("body", b"")))

        try:
            await self.app(scope, receive, capture)
        except BaseException:
            # Waiters fall back to rendering themselves rather than inheriting a
            # failure that may have been specific to this connection.
            if not future.done():
                future.set_result(None)
            raise
        finally:
            self._inflight.pop(key, None)

        body = b"".join(captured["chunks"])
        headers: list[tuple[bytes, bytes]] = captured["headers"]
        stored = self._store(key, captured["status"], headers, body)
        if not future.done():
            future.set_result(stored)

        if stored is not None:
            # Serve the miss through the same path as a hit, so both carry the same
            # validators and a client cannot tell (or cache) them differently.
            await self._replay(send, scope, stored)
        else:
            await self._write(
                send,
                captured["status"],
                headers,
                body,
                etag=None,
                cache_control=False,
            )

    def _store(
        self,
        key: str,
        status: int,
        headers: list[tuple[bytes, bytes]],
        body: bytes,
    ) -> _Entry | None:
        if status != 200 or not body:
            return None
        if not _header(headers, b"content-type").startswith(b"image/"):
            return None
        entry = _Entry(
            status,
            tuple(
                (name.lower(), value)
                for name, value in headers
                if name.lower() not in _UNSTORED_HEADERS
            ),
            body,
        )
        self._cache.put(key, entry)
        return entry

    async def _replay(self, send: Send, scope: Scope, entry: _Entry) -> None:
        if _if_none_match(scope, entry.etag):
            # 304 carries no body and no Content-Length (RFC 9110 15.4.5).
            self.not_modified += 1
            await send(
                {
                    "type": "http.response.start",
                    "status": 304,
                    "headers": self._validators(
                        entry.headers, entry.etag, body_len=None
                    ),
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return
        await self._write(
            send,
            entry.status,
            list(entry.headers),
            entry.body,
            etag=entry.etag,
            cache_control=True,
        )

    async def _write(
        self,
        send: Send,
        status: int,
        headers: list[tuple[bytes, bytes]],
        body: bytes,
        *,
        etag: str | None,
        cache_control: bool,
    ) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": self._validators(
                    headers,
                    etag,
                    body_len=len(body),
                    cache_control=cache_control,
                ),
            }
        )
        await send({"type": "http.response.body", "body": body})

    def _validators(
        self,
        headers: list[tuple[bytes, bytes]],
        etag: str | None,
        *,
        body_len: int | None,
        cache_control: bool = True,
    ) -> list[tuple[bytes, bytes]]:
        """Rewrite the connection-scoped headers, keeping everything else verbatim."""
        out = [
            (name, value)
            for name, value in headers
            if name.lower() not in {b"content-length", b"etag", b"cache-control"}
            or (name.lower() == b"cache-control" and not cache_control)
        ]
        if cache_control:
            out.append((b"cache-control", self.cache_control.encode()))
        if etag is not None:
            out.append((b"etag", etag.encode()))
        if body_len is not None:
            out.append((b"content-length", str(body_len).encode()))
        return out

    # -- observability ---------------------------------------------------------

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "hits": self.hits,
            "misses": self.misses,
            "not_modified": self.not_modified,
            "inflight": len(self._inflight),
            "cache_control": self.cache_control,
            **self._cache.stats(),
        }


def install_tile_cache(app: Any) -> bool:
    """Attach the tile cache to *app* using the environment's settings.

    Returns whether it was installed. Query :func:`installed_tile_cache` afterwards for
    the live instance and its counters.

    Order matters. ``add_middleware`` prepends, so calling this *after*
    ``CORSMiddleware`` puts the cache inside it: a replayed tile then gets its
    ``Access-Control-Allow-Origin`` from CORS for the requesting origin, rather than
    replaying one stored for a different origin.
    """
    if not cache_enabled_from_env():
        logger.info("tile response cache disabled by env")
        return False
    max_bytes = cache_bytes_from_env()
    if max_bytes <= 0:
        logger.info("tile response cache disabled (0 MiB budget)")
        return False
    control = cache_control_from_env()
    app.add_middleware(
        TileResponseCacheMiddleware,
        max_bytes=max_bytes,
        enabled=True,
        cache_control=control,
    )
    logger.info(
        "tile response cache: %.0f MiB, cache-control=%r", max_bytes / 2**20, control
    )
    return True


def installed_tile_cache() -> TileResponseCacheMiddleware | None:
    """The cache serving this process, or ``None`` when it is disabled.

    Starlette constructs middleware during stack build (first request / startup), so
    this is only populated once the app has started.
    """
    return _INSTALLED


__all__ = [
    "TileResponseCacheMiddleware",
    "cache_bytes_from_env",
    "cache_control_from_env",
    "cache_enabled_from_env",
    "canonical_query",
    "install_tile_cache",
    "installed_tile_cache",
    "store_version",
    "tile_cache_key",
]
