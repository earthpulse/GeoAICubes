"""Cache the inventory response, keyed on a cheap validation of the stores.

``list_zarr_inventory`` opens every store to read its metadata. Measured:

    backend             latency     what dominates
    filesystem            ~244 ms   opening 4 stores, reading capabilities + levels
    s3/OVH               ~7500 ms   same, over ~28 ms round-trips per store

The viewer calls it on **every page reload** and cannot begin until it returns, so that
cost is paid by every user, every time - even though the stores have not changed.

Why not a plain TTL cache: "pick up new data" is a requirement. A store appearing, or an
``optimise`` run rewriting the pyramids, must be reflected. So the cache is validated
rather than merely expired:

1. ``discover_store_ids`` is a single LIST / ``iterdir`` - cheap, always run.
2. If the set of store ids changed, rebuild. This catches added and removed stores.
3. Otherwise compare a **version token**: ``mtime``+size of each store's ``zarr.json``
   locally, or its S3 ``ETag``+size. Both are one request per store and both change
   when ``optimise`` re-consolidates metadata, which is the last thing it writes.
4. Only a changed token triggers the expensive rebuild.

A TTL bounds how often the token is even computed, so a burst of reloads costs nothing:

    attempt 1 (cold)    ~244 ms local / ~7.5 s cloud
    attempt 2..n        ~0 ms   (inside TTL, no validation at all)
    after TTL, unchanged ~one stat/HEAD per store (~1.1 s cloud), then cached again

S3 HEADs run concurrently: 4 stores x ~271 ms in series would be ~1.1 s, versus ~280 ms
with a thread pool. That is still 25x cheaper than rebuilding.

**Multiple workers.** The in-memory entry is per process, so with N uvicorn workers the
first N requests each rebuild it (measured: 254, 8, 7, 7, 253, 243, 9, 7 ms against 4
workers - the 250 ms spikes are cold workers). So the serialised inventory is also
written to a small JSON file that every worker can read. The file is
**validated exactly like the memory entry** (store set + per-store token), so a stale
file cannot outlive a data change; it only removes the N-times rebuild.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TTL_S = 30.0
#: Bound on concurrent HEAD requests when validating an S3 inventory.
_VALIDATE_WORKERS = 8


def cache_enabled_from_env() -> bool:
    """``GEOAICUBES_INVENTORY_CACHE__ENABLED``; on unless explicitly disabled."""
    raw = (os.environ.get("GEOAICUBES_INVENTORY_CACHE__ENABLED") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def cache_ttl_from_env() -> float:
    """``GEOAICUBES_INVENTORY_CACHE__TTL_S``, default 30 s.

    Long enough that a reload or a few browser tabs never revalidate, short enough that
    a new store or a fresh ``optimise`` shows up without a restart.
    """
    raw = (os.environ.get("GEOAICUBES_INVENTORY_CACHE__TTL_S") or "").strip()
    if not raw:
        return DEFAULT_TTL_S
    try:
        ttl = float(raw)
    except ValueError:
        logger.warning("ignoring non-numeric GEOAICUBES_INVENTORY_CACHE__TTL_S=%r", raw)
        return DEFAULT_TTL_S
    return max(0.0, ttl)


def _store_key(access: Any) -> str:
    """Identity of a discovery set: changing it must invalidate the cache."""
    if getattr(access, "mode", None) == "s3":
        s3 = access.s3
        return f"s3|{s3.endpoint_url}|{s3.bucket}|{s3.prefix}"
    local = access.local
    root = local.local_zarr_root() if local is not None else Path("")
    return f"fs|{root}"


def _disk_path() -> Path | None:
    """Where the shared snapshot lives, or ``None`` when persistence is off.

    Deliberately outside the repo data/ trees: this is derived state, not a deliverable.
    ``GEOAICUBES_INVENTORY_CACHE__DIR`` overrides, which Compose points at a tmpfs so a
    container restart does not resurrect a snapshot.
    """
    raw = (os.environ.get("GEOAICUBES_INVENTORY_CACHE__DIR") or "").strip()
    if raw:
        base = Path(raw)
    else:
        # System temp dir: per-host, cleared by the OS, never committed.
        import tempfile

        base = Path(tempfile.gettempdir()) / "geoaicubes"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.debug("inventory snapshot dir unusable: %s", base, exc_info=True)
        return None
    return base / "inventory-snapshot.json"


def _write_snapshot(payload: dict[str, Any]) -> None:
    """Write atomically: a half-written file would be read by another worker."""
    path = _disk_path()
    if path is None:
        return
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        logger.debug("could not persist inventory snapshot", exc_info=True)


def _read_snapshot() -> dict[str, Any] | None:
    path = _disk_path()
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.debug("inventory snapshot unreadable; ignoring", exc_info=True)
        return None


def _local_token(access: Any, store_id: str) -> str:
    """``mtime``+size of one local store's root metadata."""
    try:
        path = Path(access.local.store_path(store_id)) / "zarr.json"
        stat = path.stat()
    except Exception:
        return "?"
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


def _remote_token(access: Any, store_id: str) -> str:
    """``ETag``+size of one S3 store's root metadata (a single HEAD).

    ``ETag`` rather than ``LastModified``: S3-compatible stores differ in that field's
    presence and precision, while a re-uploaded object always changes its ETag. A
    server-side copy can preserve Last-Modified, so the ETag is the stronger signal.
    """
    from geoaicubes.io.s3 import get_s3_filesystem

    try:
        uri = access.store_s3_uri(store_id).removeprefix("s3://")
        info = get_s3_filesystem(access.s3).info(f"{uri.rstrip('/')}/zarr.json")
    except Exception:
        logger.debug("could not stat %s for validation", store_id, exc_info=True)
        return "?"
    etag = str(info.get("ETag") or "").strip('"')
    return f"{etag}-{info.get('size')}"


def _version_token(access: Any, store_ids: list[str]) -> str:
    """Combined validation token for a set of stores."""
    if not store_ids:
        return "empty"
    if getattr(access, "mode", None) == "s3":
        # HEADs are independent network calls; a pool keeps validation to ~one
        # round-trip's worth of wall time instead of one per store.
        with ThreadPoolExecutor(max_workers=_VALIDATE_WORKERS) as pool:
            parts = list(pool.map(lambda s: _remote_token(access, s), store_ids))
    else:
        parts = [_local_token(access, s) for s in store_ids]
    return ";".join(f"{sid}={part}" for sid, part in zip(store_ids, parts, strict=True))


@dataclass
class _Entry:
    stores: Any
    store_ids: list[str]
    token: str
    built_at: float
    validated_at: float
    hits: int = 0
    rebuilds: int = 1
    #: Per-store entries, so the detail endpoint can be served without a rebuild.
    by_store: dict[str, Any] = field(default_factory=dict)


class InventoryCache:
    """Validated cache for ``list_zarr_inventory`` and ``get_store_inventory``.

    Holds one entry per discovery set. Not a general-purpose cache: the inventory is a
    single small object per deployment, so the complexity of eviction would buy nothing.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, bool], _Entry] = {}
        self._lock = threading.Lock()

    # -- public ---------------------------------------------------------------

    def get_or_build(
        self,
        access: Any,
        *,
        store_ids: list[str],
        build: Any,
        probe_reads: bool = False,
    ) -> tuple[Any, bool]:
        """Return ``(inventory, from_cache)`` for the given access configuration."""
        key = (_store_key(access), probe_reads)
        now = time.monotonic()
        ttl = cache_ttl_from_env()

        with self._lock:
            entry = self._entries.get(key)

        if entry is not None and entry.store_ids == store_ids:
            if ttl > 0 and (now - entry.validated_at) < ttl:
                # Inside the window: no validation, no network.
                self._note_hit(key)
                return entry.stores, True

            token = _version_token(access, store_ids)
            if token == entry.token:
                self._note_validated(key, now)
                self._note_hit(key)
                return entry.stores, True
            logger.info(
                "inventory changed (%d stores); rebuilding", len(store_ids)
            )
        elif entry is not None:
            logger.info(
                "store set changed (%d -> %d); rebuilding inventory",
                len(entry.store_ids),
                len(store_ids),
            )

        # Cold in this process. Another worker may already have built it; its snapshot
        # is validated by the same token, so this cannot serve stale data - it only
        # avoids the N-times rebuild that multi-worker serving would otherwise cost.
        shared = self._from_snapshot(access, key, store_ids)
        if shared is not None:
            inventory, token = shared
            by_store = {s.id: s for s in getattr(inventory, "stores", [])}
            with self._lock:
                self._entries[key] = _Entry(
                    stores=inventory,
                    store_ids=list(store_ids),
                    token=token,
                    built_at=now,
                    validated_at=time.monotonic(),
                    by_store=by_store,
                )
            self._note_hit(key)
            return inventory, True

        # Rebuild outside the lock: this is the slow path (seconds on S3) and must not
        # block readers who could be served from an older valid entry.
        inventory = build(store_ids)
        token = _version_token(access, store_ids)
        by_store = {s.id: s for s in getattr(inventory, "stores", [])}
        with self._lock:
            previous = self._entries.get(key)
            self._entries[key] = _Entry(
                stores=inventory,
                store_ids=list(store_ids),
                token=token,
                built_at=now,
                validated_at=time.monotonic(),
                rebuilds=(previous.rebuilds + 1) if previous else 1,
                by_store=by_store,
            )
        self._persist(key, inventory, store_ids, token)
        return inventory, False

    # -- shared snapshot ------------------------------------------------------

    def _persist(
        self, key: tuple[str, bool], inventory: Any, store_ids: list[str], token: str
    ) -> None:
        """Publish a freshly built inventory for the other workers to pick up."""
        dump = getattr(inventory, "model_dump", None)
        if dump is None:
            return
        _write_snapshot(
            {
                "scope": key[0],
                "probe_reads": key[1],
                "store_ids": store_ids,
                "token": token,
                "built_at": time.time(),
                "payload": dump(mode="json"),
            }
        )

    def _from_snapshot(
        self, access: Any, key: tuple[str, bool], store_ids: list[str]
    ) -> tuple[Any, str] | None:
        """Load a snapshot written by another worker, if it is still valid.

        The token check is the same one the in-memory path uses, so a snapshot can
        only save work - it can never serve data that no longer matches the stores.
        """
        snapshot = _read_snapshot()
        if not snapshot:
            return None
        if snapshot.get("scope") != key[0]:
            return None
        if bool(snapshot.get("probe_reads")) != key[1]:
            return None
        if list(snapshot.get("store_ids") or []) != list(store_ids):
            return None
        token = _version_token(access, store_ids)
        if token != snapshot.get("token"):
            return None
        from geoaicubes.api.schemas.inventory import ZarrInventoryList

        try:
            inventory = ZarrInventoryList.model_validate(snapshot["payload"])
        except Exception:
            logger.debug("inventory snapshot did not validate", exc_info=True)
            return None
        return inventory, token

    def get_store(self, access: Any, store_id: str) -> Any | None:
        """One store from any warm entry, without touching the backend."""
        key_prefix = _store_key(access)
        with self._lock:
            for (cached_key, _probe), entry in self._entries.items():
                if cached_key != key_prefix:
                    continue
                found = entry.by_store.get(store_id)
                if found is not None:
                    return found
        return None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = []
            for (scope, probe), entry in self._entries.items():
                rows.append(
                    {
                        "scope": scope,
                        "probe_reads": probe,
                        "stores": len(entry.store_ids),
                        "hits": entry.hits,
                        "rebuilds": entry.rebuilds,
                        "token": entry.token[:48],
                        "age_s": round(time.monotonic() - entry.built_at, 1),
                        "validated_age_s": round(
                            time.monotonic() - entry.validated_at, 1
                        ),
                    }
                )
        return {
            "enabled": cache_enabled_from_env(),
            "ttl_s": cache_ttl_from_env(),
            "entries": rows,
        }

    # -- internals -------------------------------------------------------------

    def _note_hit(self, key: tuple[str, bool]) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry.hits += 1

    def _note_validated(self, key: tuple[str, bool], now: float) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry.validated_at = now


_CACHE = InventoryCache()


def get_inventory_cache() -> InventoryCache:
    return _CACHE
