"""Serve the generated static STAC catalog over HTTP (D3.1).

A *static* catalog, not a STAC API: plain files at stable URLs, which is exactly what
STAC Browser expects when no ``conformsTo`` is advertised. Every link inside the
documents is absolute, pointing at ``GEOAICUBES_STAC__BASE_URL``, so the files can sit
behind any host, CDN or object store without being rewritten - including the EOTDL
bucket the publication step uses.

Served read-only: the catalog is a build artefact of ``geoaicubes stac build``, and
letting the API write it would make the two disagree about what was published.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from geoaicubes.config import DATA_MOUNT_PATH, stac_root_from_env

logger = logging.getLogger(__name__)

#: Path the catalog is mounted at. Matches ``config.DEFAULT_STAC_ROUTE``.
STAC_MOUNT = "/api/v1/stac"


class StacStaticFiles(StaticFiles):
    """``StaticFiles`` that logs an unexpected failure without a stack trace.

    A missing document is an ordinary 404 (a client following a stale link), so it is
    logged at debug level; anything else is a real problem and keeps its traceback.
    """

    async def get_response(self, path: str, scope):  # type: ignore[override]
        from starlette.exceptions import HTTPException

        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code == 404:
                logger.debug("STAC document not found: %s", path)
            else:
                logger.warning("STAC document failed (%s): %s", exc.status_code, path)
            raise
        except Exception:
            logger.exception("STAC document not served: %s", path)
            raise


def mount_stac(
    app: FastAPI,
    root: Path | None = None,
    *,
    files: object | None = None,
    serve_api: bool = True,
) -> bool:
    """Mount the catalog at :data:`STAC_MOUNT` if it exists.

    Returns whether it was mounted. A repo without a built catalog must still start -
    the API is useful without it, and failing at import time would make every test and
    container depend on having run ``stac build`` first.

    ``serve_api`` reflects whether the interactive STAC API is registered: with it, the
    mount must not serve an index for the root path, because the landing page route owns
    ``/api/v1/stac`` and a silent 404 from here would mask a routing mistake.
    """
    directory = root or (files.root if files is not None else stac_root_from_env())
    if not (directory / "catalog.json").is_file():
        logger.info(
            "no STAC catalog at %s; run `geoaicubes stac build` to create one",
            directory,
        )
        return False
    app.mount(
        STAC_MOUNT,
        StacStaticFiles(directory=directory, html=False),
        name="stac",
    )
    logger.info("STAC catalog mounted from %s at %s", directory, STAC_MOUNT)
    return True


def mount_data(app: FastAPI, root: Path | None = None) -> bool:
    """Serve the Zarr tree read-only at :data:`DATA_MOUNT_PATH`.

    STAC assets need a resolvable URL, and a Zarr store is a directory tree, so there
    is no single-file form a relative link could point at. Serving the tree is what
    makes ``assets[].href`` followable by ``xr.open_zarr`` and by clients that read
    Zarr over HTTP - while keeping the catalog itself free of host-specific URLs.

    Off unless ``GEOAICUBES_STAC__SERVE_DATA`` is true, because exposing the whole demo
    tree over HTTP is a deployment decision, not a safe default.
    """
    import os

    if os.environ.get("GEOAICUBES_STAC__SERVE_DATA", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }:
        return False

    from geoaicubes.config import load_local_data_from_env

    directory = root or load_local_data_from_env().local_zarr_root()
    if not directory.is_dir():
        logger.warning(
            "Zarr root missing, not serving %s: %s", DATA_MOUNT_PATH, directory
        )
        return False
    app.mount(
        DATA_MOUNT_PATH,
        StacStaticFiles(directory=directory, html=False),
        name="zarr-data",
    )
    logger.info("Zarr tree mounted read-only at %s from %s", DATA_MOUNT_PATH, directory)
    return True


__all__ = ["DATA_MOUNT_PATH", "STAC_MOUNT", "mount_data", "mount_stac"]
