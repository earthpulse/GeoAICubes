"""Measurement primitives: read counting, cold cache, memory, clock.

Verified against xarray 2026.9 / zarr 3.4.2:

* Patching the store classes (``get`` / ``get_partial_values``) works for
  ``LocalStore``, ``FsspecStore``, ``ObjectStore`` and ``MemoryStore`` — all
  four define both methods in their own ``__dict__``, so no inherited method
  is shadowed and restore is exact.
* Passing a ``WrapperStore`` or ``LoggingStore`` subclass to
  ``xr.open_zarr(store=...)`` reports ZERO reads. Do not build on that route.

Everything here is unprivileged: ``POSIX_FADV_DONTNEED`` instead of
``drop_caches``, so cache state is reported as ``cold(fadvise)``.
"""

from __future__ import annotations

import os
import socket
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zarr.storage import FsspecStore, LocalStore, MemoryStore, ObjectStore

_STORE_CLASSES: tuple[type, ...] = (LocalStore, FsspecStore, ObjectStore, MemoryStore)


@dataclass
class ReadTally:
    """Store-level fetch accounting for one timed block."""

    gets: int = 0
    partial_gets: int = 0
    index_fetches: int = 0
    range_fetches: int = 0
    full_fetches: int = 0
    wire_bytes: int = 0

    @property
    def roundtrips(self) -> int:
        return self.gets + self.partial_gets

    def reset(self) -> None:
        self.gets = 0
        self.partial_gets = 0
        self.index_fetches = 0
        self.range_fetches = 0
        self.full_fetches = 0
        self.wire_bytes = 0

    def _classify(self, byte_range: Any, nbytes: int) -> None:
        name = type(byte_range).__name__ if byte_range is not None else "full"
        if "Suffix" in name:
            self.index_fetches += 1
        elif byte_range is not None:
            self.range_fetches += 1
        else:
            self.full_fetches += 1
        self.wire_bytes += nbytes

    def as_dict(self) -> dict[str, int]:
        return {
            "gets": self.gets,
            "partial_gets": self.partial_gets,
            "roundtrips": self.roundtrips,
            "index_fetches": self.index_fetches,
            "range_fetches": self.range_fetches,
            "full_fetches": self.full_fetches,
            "wire_bytes": self.wire_bytes,
        }


def _make_get(tally: ReadTally, original: Callable[..., Any]) -> Callable[..., Any]:
    async def get(
        self: Any, key: str, prototype: Any = None, byte_range: Any = None
    ) -> Any:
        buf = await original(self, key, prototype=prototype, byte_range=byte_range)
        tally.gets += 1
        tally._classify(byte_range, len(buf) if buf is not None else 0)
        return buf

    return get


def _make_partial(tally: ReadTally, original: Callable[..., Any]) -> Callable[..., Any]:
    async def get_partial_values(
        self: Any, prototype: Any, key_ranges: Any
    ) -> list[Any]:
        key_ranges = list(key_ranges)
        out = await original(self, prototype, key_ranges)
        for (_key, byte_range), buf in zip(key_ranges, out, strict=False):
            tally.partial_gets += 1
            tally._classify(byte_range, len(buf) if buf is not None else 0)
        return out

    return get_partial_values


@contextmanager
def count_reads() -> Iterator[ReadTally]:
    """Count store-level fetches for everything inside the block."""
    tally = ReadTally()
    saved: dict[tuple[type, str], Any] = {}
    try:
        for cls in _STORE_CLASSES:
            for name, factory in (
                ("get", _make_get),
                ("get_partial_values", _make_partial),
            ):
                original = getattr(cls, name)
                saved[(cls, name)] = original
                setattr(cls, name, factory(tally, original))
        yield tally
    finally:
        for (cls, name), original in saved.items():
            setattr(cls, name, original)


def drop_cache(store: Path) -> int:
    """Evict one store's objects from the page cache. Returns files touched."""
    if not hasattr(os, "posix_fadvise"):
        return 0
    touched = 0
    for path in store.rglob("*"):
        if not path.is_file():
            continue
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            touched += 1
        except OSError:
            pass
        finally:
            os.close(fd)
    return touched


def proc_read_bytes() -> int:
    """Block-device bytes read by this process; 0 on a fully warm read."""
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def peak_rss_mb() -> float:
    """Cumulative peak RSS for the process (monotonic — never decreases)."""
    import resource

    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def current_rss_mb() -> float:
    """Resident set size right now, so a per-case delta is meaningful."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1024**2, 1)
    except (OSError, IndexError, ValueError):
        return peak_rss_mb()


@contextmanager
def rss_delta() -> Iterator[dict[str, float]]:
    """Record how much RSS a single case adds.

    ``peak`` alone only ever grows, so it cannot attribute cost to one case.
    """
    before = current_rss_mb()
    box: dict[str, float] = {"before": before, "after": before, "delta": 0.0}
    try:
        yield box
    finally:
        after = current_rss_mb()
        box["after"] = after
        box["delta"] = round(max(after - before, 0.0), 1)


def tcp_connect_ms(host: str, port: int = 443, timeout: float = 5.0) -> float | None:
    """Time one TCP connect. Warm-up connect included in the sample."""
    try:
        socket.create_connection((host, port), timeout=timeout).close()
    except OSError:
        return None
    t0 = time.perf_counter()
    try:
        socket.create_connection((host, port), timeout=timeout).close()
    except OSError:
        return None
    return (time.perf_counter() - t0) * 1000


class Stopwatch:
    """Monotonic wall clock with ms result available after ``__exit__``."""

    def __enter__(self) -> Stopwatch:
        self.t0 = time.perf_counter()
        self.ms = 0.0
        return self

    def __exit__(self, *exc: object) -> None:
        self.ms = (time.perf_counter() - self.t0) * 1000
