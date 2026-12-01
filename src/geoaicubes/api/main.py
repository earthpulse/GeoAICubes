"""Uvicorn entry: ``uv run uvicorn geoaicubes.api.main:app``.

Tile rendering is CPU-bound (read + reproject + encode, measured 130-240 ms per 512 px
tile) and a fitted viewport needs 15-40 of them at once, so one worker serialises the
whole first paint. ``GEOAICUBES_API_WORKERS`` sets how many processes serve.

Two constraints worth knowing, both enforced here rather than left to fail quietly:

* **Uvicorn ignores ``workers`` when ``reload`` is on** (it logs a warning and starts
  one process). Reload is a development convenience; workers are the production lever.
  Asking for both is a mistake, so this refuses instead of appearing to work.
* **The tile cache is per process.** With N workers the cache budget is N x the
  configured size and a tile can be rendered once per worker before it is warm
  everywhere. That is a cost, not a correctness problem, and it is why the default
  stays at 1 for development.
"""

from __future__ import annotations

import logging
import os

from geoaicubes.api.app import create_app

app = create_app()

logger = logging.getLogger(__name__)

DEFAULT_WORKERS = 1
#: Ceiling so a typo cannot fork the machine into swap during a demo.
MAX_WORKERS = 16


def workers_from_env() -> int:
    """``GEOAICUBES_API_WORKERS`` clamped to a sane range; 1 when unset.

    The code default is deliberately the conservative one: with no configuration, serve
    a single process, which is correct on any machine and needs no memory budget. The
    deployment sets the real value - ``config/.env.example`` and Compose ship **8**.

    Why 8 there: tile rendering is CPU-bound and a fitted viewport needs 15-40 tiles, so
    workers are the dominant lever on first paint. Measured, 15-tile cold viewport,
    6 parallel connections (48-core host):

        workers=1  ~3200 ms
        workers=4  ~1800 ms
        workers=8   ~930 ms
        workers=16  no better than 8

    The curve flattens at 8 because the wall clock is limited by request concurrency
    rather than core count. Each worker carries its own tile cache, so memory is
    ``workers x GEOAICUBES_TILE_CACHE__MB`` (8 x 512 MiB shipped).
    """
    raw = (os.environ.get("GEOAICUBES_API_WORKERS") or "").strip()
    if not raw:
        return DEFAULT_WORKERS
    try:
        value = int(raw)
    except ValueError:
        logger.warning("ignoring non-numeric GEOAICUBES_API_WORKERS=%r", raw)
        return DEFAULT_WORKERS
    if value < 1:
        return DEFAULT_WORKERS
    if value > MAX_WORKERS:
        logger.warning(
            "GEOAICUBES_API_WORKERS=%d clamped to %d", value, MAX_WORKERS
        )
        return MAX_WORKERS
    return value


def reload_from_env() -> bool:
    return os.environ.get("GEOAICUBES_API_RELOAD", "").lower() in {"1", "true", "yes"}


def main() -> None:
    import uvicorn

    reload = reload_from_env()
    workers = workers_from_env()

    if reload and workers > 1:
        # Fail loudly. Uvicorn would otherwise start a single worker and the setting
        # would look applied while having no effect on the latency it was meant to fix.
        msg = (
            f"GEOAICUBES_API_RELOAD=true cannot be combined with "
            f"GEOAICUBES_API_WORKERS={workers}: uvicorn ignores 'workers' under "
            f"'reload'. Drop reload for a multi-worker server."
        )
        raise SystemExit(msg)

    # An import string is required for multiple workers: each child imports the app
    # itself, so it cannot receive an already-built object.
    target = "geoaicubes.api.main:app" if workers > 1 else app

    uvicorn.run(
        target,
        host="0.0.0.0",
        port=int(os.environ.get("GEOAICUBES_API_PORT", "8000")),
        reload=reload,
        workers=workers,
    )


if __name__ == "__main__":
    main()
