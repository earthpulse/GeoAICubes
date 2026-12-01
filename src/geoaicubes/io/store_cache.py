"""Open Zarr stores once per process and reuse the handle.

Measured on the OVH endpoint, opening a store costs 6-15 round-trips and 0.57-1.48 s
before a single pixel is read:

    store       open     round-trips
    orto      1478 ms        15
    s2         985 ms        12
    nDSM       887 ms         9
    cobertes   571 ms         6

Paying that per request dominates small reads. ``A1/batched`` spends ~1.4 s in the
cloud against 8 round-trips of actual data; a ``s2`` z13 tile spends all 12 of its
round-trips on the open alone.

This module holds one ``FsspecStore``/``Dataset`` per (uri, group) for the life of the
process, so a serving loop or an inference job pays the cost once.

Deliberately NOT used by ``geoaicubes.perf.readers``: the benchmark needs a cold,
unpooled client so its request counts stay honest. The two paths have different jobs —
see ``docs/performance-report.md`` §7 item 1, which flagged this experiment and left it
unrun.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import xarray as xr

logger = logging.getLogger(__name__)

StoreTarget = Path | str

# Groups that hold a derived resolution level, e.g. "overviews/L2".
DEFAULT_OVERVIEW_ROOT = "overviews"


def is_remote(target: StoreTarget) -> bool:
    """True for object-store URIs, False for local paths."""
    return isinstance(target, str) and "://" in target


def remote_options() -> dict[str, Any]:
    """s3fs options for a long-lived handle: pool connections, still no read-ahead.

    ``default_cache_type="none"`` is kept on purpose. Caching would hide the wire
    cost this library measures and is the caller's choice, not ours. What we do turn
    on is ``skip_instance_cache=False``, which lets fsspec hand back the same
    filesystem (and therefore the same TLS sessions and botocore client) every time.
    """
    from geoaicubes.config import get_s3_settings

    cfg = get_s3_settings()
    endpoint = str(cfg.endpoint_url or "")
    return {
        "key": cfg.access_key_id,
        "secret": cfg.secret_access_key,
        "client_kwargs": {"endpoint_url": endpoint, "region_name": cfg.region},
        "config_kwargs": {"s3": {"addressing_style": "path"}},
        "use_ssl": endpoint.startswith("https://"),
        "default_cache_type": "none",
        "use_listings_cache": False,
        "skip_instance_cache": False,
    }


def build_store(target: StoreTarget) -> Any:
    """Open a whole-group store: ``FsspecStore`` remotely, plain path locally."""
    if is_remote(target):
        from zarr.storage import FsspecStore

        return FsspecStore.from_url(
            str(target), read_only=True, storage_options=remote_options()
        )
    return target


@dataclass
class _Entry:
    dataset: xr.Dataset
    lock: threading.Lock = field(default_factory=threading.Lock)
    refs: int = 0


class StoreCache:
    """Process-wide cache of open datasets, keyed by (uri, group).

    Not thread-safe to mutate: ``get`` holds a class-level lock while it opens, so
    two threads asking for the same store concurrently open it once. Per-entry locks
    are handed out for callers that want to serialise reads on one dataset (zarr
    reads are async under the hood and xarray reuses the store's event loop).
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str | None], _Entry] = {}
        self._lock = threading.Lock()

    def get(
        self,
        target: StoreTarget,
        *,
        group: str | None = None,
        chunks: Any = None,
        consolidated: bool = True,
    ) -> xr.Dataset:
        """Return a cached dataset, opening it on first use."""
        key = (str(target), group)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                store = build_store(target)
                ds = xr.open_zarr(
                    store,
                    group=group,
                    consolidated=consolidated,
                    chunks=chunks,
                    decode_coords="all",
                )
                entry = _Entry(dataset=ds)
                self._entries[key] = entry
                logger.debug("opened store %s group=%s", target, group)
            entry.refs += 1
            return entry.dataset

    def lock_for(self, target: StoreTarget, group: str | None = None) -> threading.Lock:
        """Per-dataset lock, so concurrent reads on one handle can be serialised."""
        self.get(target, group=group)
        return self._entries[(str(target), group)].lock

    def release(self, target: StoreTarget, group: str | None = None) -> None:
        """Drop one reference; close when the last one goes."""
        key = (str(target), group)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            entry.refs -= 1
            if entry.refs <= 0:
                with _closing(entry.dataset):
                    pass
                del self._entries[key]

    def clear(self) -> None:
        with self._lock:
            for entry in self._entries.values():
                with _closing(entry.dataset):
                    pass
            self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


class _closing:
    """Context manager that suppresses close errors (some backends raise)."""

    def __init__(self, ds: xr.Dataset) -> None:
        self._ds = ds

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> bool:
        try:
            self._ds.close()
        except Exception:
            logger.debug("close failed for %r", self._ds, exc_info=True)
        return False


_CACHE = StoreCache()


def get_store_cache() -> StoreCache:
    """The process-wide cache."""
    return _CACHE


def open_cached(
    target: StoreTarget,
    *,
    group: str | None = None,
    chunks: Any = None,
    consolidated: bool = True,
) -> xr.Dataset:
    """Convenience wrapper over the process cache."""
    return _CACHE.get(target, group=group, chunks=chunks, consolidated=consolidated)


def close_cached(target: StoreTarget, group: str | None = None) -> None:
    _CACHE.release(target, group=group)


def cached_dataset(
    target: StoreTarget,
    *,
    group: str | None = None,
    chunks: Any = None,
    consolidated: bool = True,
) -> Iterator[xr.Dataset]:
    """Context manager: acquire a cached dataset and release it on exit.

    ``iter``-style rather than ``@contextmanager`` so a failed open does not leak a
    reference count.
    """
    ds = _CACHE.get(target, group=group, chunks=chunks, consolidated=consolidated)
    try:
        yield ds
    finally:
        _CACHE.release(target, group=group)


# --- resolution level registry -------------------------------------------------


def overview_group(root: str, level: int) -> str:
    """Group path for one overview level, e.g. ``overviews/L2``."""
    return f"{root}/L{level}"


def overview_groups(
    target: StoreTarget, root: str = DEFAULT_OVERVIEW_ROOT
) -> list[str]:
    """List the overview groups present in a store, deepest (coarsest) last.

    Returns ``[]`` for a store with no pyramid, which callers should treat as
    "serve L0 only" rather than as an error.

    Checks the filesystem for local stores rather than consolidated metadata: a level
    written moments ago is not in that metadata yet, and trusting it would hide the
    level and silently serve full resolution.
    """
    import zarr

    if not is_remote(target):
        directory = Path(str(target)) / root
        if not directory.is_dir():
            return []
        names = sorted(
            (
                p.name
                for p in directory.iterdir()
                if p.is_dir() and p.name.startswith("L") and p.name[1:].isdigit()
            ),
            key=lambda n: int(n[1:]),
        )
        return [f"{root}/{n}" for n in names]

    try:
        group = zarr.open_group(build_store(target), mode="r")
    except Exception:
        return []
    if root not in set(group.group_keys()):
        return []
    names = [n for n in group[root].group_keys() if n.startswith("L")]
    return sorted(
        (f"{root}/{n}" for n in names),
        key=lambda p: int(p.rsplit("L", 1)[1]),
    )
