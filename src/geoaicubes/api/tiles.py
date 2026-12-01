"""TiTiler Xarray mount for GeoAICubes (Step 1 I5, D2.1 overview serving).

Overviews in a Zarr store are inert until the tiler asks for them:
``rio_tiler.io.xarray.XarrayReader`` has no multiscale support and always reads the
array it is handed. Measured on ``orto``, one z13 tile:

    level        latency    round-trips      bytes
    L0 0.25 m     3268 ms           1800    795.7 MB
    L16 m           60 ms              8      0.66 MB

The stock ``titiler.xarray`` reader accepts a ``group`` query parameter but has no
notion of zoom, so every client would have to know the pyramid layout itself.

Design note - why a ``Reader`` subclass
--------------------------------------
Level selection has to happen before the dataset is opened, because ``Reader`` opens it
in ``__attrs_post_init__``. Three other hooks were tried and each fails:

* ``path_dependency`` only receives ``url``; no zoom.
* ``tile_dependency`` is resolved *after* ``reader_dependency``.
* ``reader_dependency`` is mounted on every route, including ``/info`` and
  ``/tilejson.json``. Declaring ``z`` there as ``Path`` works but 422s those routes;
  declaring it as an optional ``Query`` makes FastAPI reject the whole app with
  "Path parameters cannot have default values", because it matches the parameter by
  name against the route template.

Subclassing ``Reader`` sidesteps all of it: titiler instantiates the reader per
request with whatever params it has, and the subclass can consult the zoom from a
``tile_z`` field it sets itself. A store with no pyramid behaves exactly as before.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Annotated

import attr
from fastapi import FastAPI, Query, Request
from titiler.core.errors import DEFAULT_STATUS_CODES, add_exception_handlers
from titiler.xarray.extensions import DatasetMetadataExtension, ValidateExtension
from titiler.xarray.factory import TilerFactory
from titiler.xarray.io import Reader

from geoaicubes.io.s3 import apply_s3_env

logger = logging.getLogger(__name__)

TILE_MOUNT_PREFIX = "/tiles/zarr"


def tile_group_for(
    src_path: str,
    *,
    tile_z: int | None,
    group: str | None = None,
    auto_level: bool = True,
    level_prefer: str = "finer",
) -> str | None:
    """Group to open for one tile request; ``None`` means the base array.

    Public entry point so the API, the viewer's tile-template builder and tests all
    agree on the same rule.

    * An explicit ``group`` is returned unchanged - a client that names a level is
      never overridden.
    * ``auto_level=False`` or no zoom disables selection entirely.
    * Any failure (unreadable store, no coordinates) returns ``None`` rather than
      failing the request, so tiling never breaks because of a selection bug.
    """
    if group is not None or not auto_level or tile_z is None:
        return group

    from geoaicubes.io.levels import level_from_query

    try:
        level = level_from_query(
            src_path, zoom=tile_z, enabled=True, prefer=level_prefer
        )
    except Exception:
        logger.warning("level selection failed for %s", src_path, exc_info=True)
        return None
    return level.group if level else None


@attr.s(auto_attribs=True)
class LevelAwareReader(Reader):
    """Reader whose ``group`` may be pre-resolved by :func:`level_reader_params`.

    Selection itself happens in the reader dependency, not here: that dependency runs
    before the reader is constructed and can see the request's zoom, which is the only
    place the information exists. The class is kept as a distinct type so the wiring is
    visible and testable (``build_tiler().reader is LevelAwareReader``); it adds no
    behaviour of its own.
    """


@dataclass
class ReaderParams:
    """Reader kwargs for one tile request.

    Must expose ``as_dict()`` because titiler calls ``reader_params.as_dict()`` on the
    dependency result. ``src_path`` is deliberately excluded: the endpoint passes it
    positionally as ``self.reader(src_path, **reader_params.as_dict())``.
    """

    variable: str
    group: str | None = None
    decode_times: bool = True
    sel: list[str] | None = None
    method: str | None = None

    def as_dict(self, exclude_none: bool = True) -> dict:
        out = {
            "variable": self.variable,
            "group": self.group,
            "decode_times": self.decode_times,
            "sel": self.sel,
            "method": self.method,
        }
        if not exclude_none:
            return out
        return {k: v for k, v in out.items() if v is not None}


def level_reader_params(
    request: Request,
    url: Annotated[str, Query(description="Dataset URL")],
    variable: Annotated[str, Query(description="Xarray variable name")],
    group: Annotated[
        str | None,
        Query(description="Explicit zarr group; overrides level selection"),
    ] = None,
    auto_level: Annotated[
        bool,
        Query(description="Select a resolution level from the tile zoom"),
    ] = True,
    level_prefer: Annotated[
        str,
        Query(description="'finer' keeps sharpness; 'cheapest' takes the coarsest"),
    ] = "finer",
    decode_times: Annotated[bool | None, Query()] = None,
    sel: Annotated[list[str] | None, Query()] = None,
    method: Annotated[str | None, Query()] = None,
) -> dict:
    """Reader params, with the level resolved from this request's zoom.

    This is titiler's ``reader_dependency``, which the tile endpoint *does* invoke -
    verified by spying on it. ``path_dependency`` looked like the natural hook but is
    never called: titiler's route closure captured it at class-definition time, so
    overriding it on the factory has no effect (the route 422s on ``url`` while the
    override stays at zero calls).

    The zoom comes from ``request.path_params``, so no ``z`` parameter is declared here
    - one declaration cannot serve both ``/tiles/{z}`` and ``/info`` routes.

    Returns a :class:`ReaderParams` whose ``as_dict()`` drops ``None``, which is what
    titiler calls on the dependency result.
    """
    raw = request.path_params.get("z")
    try:
        zoom = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        zoom = None

    resolved = group
    if resolved is None and auto_level and zoom is not None:
        resolved = tile_group_for(
            url, tile_z=zoom, auto_level=True, level_prefer=level_prefer
        )
        if resolved:
            logger.debug("z%d -> %s for %s", zoom, resolved, url)

    return ReaderParams(
        variable=variable,
        group=resolved,
        decode_times=True if decode_times is None else decode_times,
        sel=sel,
        method=method,
    )


def build_tiler() -> TilerFactory:
    """Tiler factory whose reader resolves a resolution level from the tile zoom."""
    return TilerFactory(
        extensions=[
            DatasetMetadataExtension(),
            ValidateExtension(),
        ],
        reader=LevelAwareReader,
        reader_dependency=level_reader_params,
        router_prefix=TILE_MOUNT_PREFIX,
    )


def mount_zarr_tiler(app: FastAPI) -> None:
    """Register multidimensional tile routes under ``/tiles/zarr``."""
    apply_s3_env()
    tiler = build_tiler()
    app.include_router(
        tiler.router,
        prefix=TILE_MOUNT_PREFIX,
        tags=["tiles"],
    )
    add_exception_handlers(app, DEFAULT_STATUS_CODES)


__all__ = [
    "TILE_MOUNT_PREFIX",
    "LevelAwareReader",
    "build_tiler",
    "mount_zarr_tiler",
    "tile_group_for",
]
