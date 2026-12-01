"""Emit OGC GeoZarr convention metadata on a Zarr store.

GeoZarr is not one format. It is a set of composable, UUID-identified conventions
declared in a ``zarr_conventions`` array on the root group:

* ``multiscales`` - pyramid layout and relative transforms (``multiscales``)
* ``proj`` - coordinate reference system (``proj:code``)
* ``spatial`` - absolute affine transform and bbox (``spatial:transform``)

Spec: https://github.com/zarr-conventions/multiscales (v0.1, classification **Pilot**).
The convention is *safely ignorable* by design - it changes only how data is
interpreted, never how it is encoded - so adding it cannot break an existing reader,
including ours.

This module is deliberately additive: ``geoaicubes_overviews`` is still written so
anything already consuming it keeps working, and the standard keys sit alongside.

Why bother: the relative ``transform.scale`` per level is exactly the relationship our
hand-rolled ``overviews/L<n>`` naming only implied, and ``spatial:transform`` per
layout entry is the spec's answer to the per-level georeferencing that produced two
blank-tile bugs during the first pyramid build.
"""

from __future__ import annotations

import json
import logging
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

logger = logging.getLogger(__name__)

# Pinned to v0.1 because the schema URL must carry a tag. v1 is expected before the
# end of 2026 with breaking changes possible; re-pinning is a metadata-only update.
MULTISCALES_UUID = "d35379db-88df-4056-af3a-620245f8e347"
PROJ_UUID = "f17cb550-5864-4468-aeb7-f3180cfb622f"
SPATIAL_UUID = "689b58e2-cf7b-45e0-9fff-9cfc0883d6b4"

_BASE = "https://raw.githubusercontent.com/zarr-conventions"
_TAG = "refs/tags/v0.1"

CONVENTIONS: tuple[dict[str, str], ...] = (
    {
        "schema_url": f"{_BASE}/multiscales/{_TAG}/schema.json",
        "spec_url": "https://github.com/zarr-conventions/multiscales/blob/v0.1/README.md",
        "uuid": MULTISCALES_UUID,
        "name": "multiscales",
        "description": "Multiscale layout of zarr datasets",
    },
    {
        "schema_url": f"{_BASE}/proj/{_TAG}/schema.json",
        "spec_url": "https://github.com/zarr-conventions/proj/blob/v0.1/README.md",
        "uuid": PROJ_UUID,
        "name": "proj",
        "description": "Coordinate reference system information for geospatial data",
    },
    {
        "schema_url": f"{_BASE}/spatial/{_TAG}/schema.json",
        "spec_url": "https://github.com/zarr-conventions/spatial/blob/v0.1/README.md",
        "uuid": SPATIAL_UUID,
        "name": "spatial",
        "description": "Spatial coordinate information",
    },
)

DEFAULT_ROOT = "overviews"
BASE_ASSET = "0"


@dataclass(frozen=True)
class LevelMeta:
    """One resolution level as GeoZarr describes it."""

    asset: str  # path relative to the group holding ``multiscales``
    factor: int  # decimation relative to the base level
    transform: tuple[float, float, float, float]  # (x0, dx, y0, dy) absolute
    shape: tuple[int, int]  # (height, width)


def _geotransform(ds: xr.Dataset) -> tuple[float, float, float, float] | None:
    """``(x0, dx, y0, dy)`` from ``spatial_ref``, else inferred from coordinates."""
    if "spatial_ref" in ds:
        raw = ds["spatial_ref"].attrs.get("GeoTransform")
        if isinstance(raw, str):
            parts = raw.split()
            if len(parts) >= 6:
                try:
                    return (
                        float(parts[0]),
                        float(parts[1]),
                        float(parts[3]),
                        float(parts[5]),
                    )
                except ValueError:
                    pass
    # Fall back to the coordinate values: these are pixel centres, so shift by half a
    # pixel to recover the corner an affine transform is anchored on.
    if "x" in ds.coords and "y" in ds.coords and ds.sizes.get("x", 0) > 1:
        xs = np.asarray(ds["x"].values, dtype="float64")
        ys = np.asarray(ds["y"].values, dtype="float64")
        dx = float(xs[1] - xs[0])
        dy = float(ys[1] - ys[0])
        return (float(xs[0] - dx / 2), dx, float(ys[0] - dy / 2), dy)
    return None


def _epsg(store: Path) -> str | None:
    """``EPSG:xxxx`` from the base array's ``spatial_ref``."""
    try:
        with xr.open_zarr(store, consolidated=True, chunks=None) as ds:
            if "spatial_ref" not in ds:
                return None
            attrs = ds["spatial_ref"].attrs
            code = attrs.get("epsg_code")
            if code:
                return f"EPSG:{code}"
            if isinstance(attrs.get("crs_wkt"), str):
                from geoaicubes.io.inventory import _crs_from_wkt

                return _crs_from_wkt(attrs["crs_wkt"])
    except Exception:
        logger.debug("could not read CRS for %s", store, exc_info=True)
    return None


def collect_levels(store: Path, *, root: str = DEFAULT_ROOT) -> list[LevelMeta]:
    """Base level plus every ``<root>/L<n>`` group, finest first."""
    levels: list[LevelMeta] = []
    with xr.open_zarr(store, consolidated=True, chunks=None) as ds:
        gt = _geotransform(ds)
        if gt is not None:
            levels.append(
                LevelMeta(
                    asset=BASE_ASSET,
                    factor=1,
                    transform=gt,
                    shape=(int(ds.sizes["y"]), int(ds.sizes["x"])),
                )
            )

    overview_dir = store / root
    if overview_dir.is_dir():
        names = sorted(
            (p.name for p in overview_dir.iterdir() if p.is_dir()),
            key=lambda n: int(n[1:]) if n[1:].isdigit() else 10**9,
        )
        for name in names:
            if not (name.startswith("L") and name[1:].isdigit()):
                continue
            try:
                # Read the level fresh rather than through the root's consolidated
                # view: a level written moments ago is not in that metadata yet, and
                # trusting it silently drops the level from the layout.
                with xr.open_zarr(
                    store, group=f"{root}/{name}", consolidated=False, chunks=None
                ) as ds:
                    gt = _geotransform(ds)
                    if gt is None:
                        logger.warning("level %s has no transform; skipped", name)
                        continue
                    levels.append(
                        LevelMeta(
                            asset=f"{root}/{name}",
                            factor=int(name[1:]),
                            transform=gt,
                            shape=(int(ds.sizes["y"]), int(ds.sizes["x"])),
                        )
                    )
            except Exception:
                logger.warning("could not read level %s in %s", name, store.name)
    return levels


def build_multiscales(levels: list[LevelMeta]) -> dict[str, Any]:
    """``multiscales`` object with relative transforms and absolute positioning.

    ``scale`` is *relative to ``derived_from``*, so the first level gets 1.0 and each
    later level gets the ratio to its parent. Chaining rather than comparing to the
    base is what lets an irregular ladder (8 then 64) be described without assuming a
    uniform power-of-two progression.

    ``spatial:transform`` is the absolute 6-element affine ``[dx, 0, x0, 0, dy, y0]``,
    matching GDAL's GeoTransform ordering. It is a 6-tuple by spec, not 4.
    """
    if not levels:
        return {"layout": []}

    layout: list[dict[str, Any]] = []
    previous: LevelMeta | None = None
    for level in levels:
        scale = 1.0 if previous is None else level.factor / previous.factor
        entry: dict[str, Any] = {
            "transform": {"scale": [scale, scale], "translation": [0.0, 0.0]},
            "spatial:transform": list(_affine6(level.transform)),
            "spatial:shape": list(level.shape),
            "asset": level.asset,
        }
        if previous is not None:
            entry["derived_from"] = previous.asset
        layout.append(entry)
        previous = level

    return {"layout": layout, "resampling_method": "average"}


def _affine6(gt: tuple[float, float, float, float]) -> tuple[float, ...]:
    """``(x0, dx, y0, dy)`` -> GDAL-order ``[dx, 0, x0, 0, dy, y0]``."""
    x0, dx, y0, dy = gt
    return (dx, 0.0, x0, 0.0, dy, y0)


def geozarr_attributes(store: Path, *, root: str = DEFAULT_ROOT) -> dict[str, Any]:
    """Attributes to merge onto the store's root group."""
    levels = collect_levels(store, root=root)
    attrs: dict[str, Any] = {"zarr_conventions": [dict(c) for c in CONVENTIONS]}
    if levels:
        attrs["multiscales"] = build_multiscales(levels)
        base = levels[0]
        x0, dx, y0, dy = base.transform
        height, width = base.shape
        attrs["spatial:dimensions"] = ["Y", "X"]
        attrs["spatial:transform"] = list(_affine6(base.transform))
        attrs["spatial:shape"] = [height, width]
        attrs["spatial:bbox"] = [
            min(x0, x0 + dx * width),
            min(y0, y0 + dy * height),
            max(x0, x0 + dx * width),
            max(y0, y0 + dy * height),
        ]
    epsg = _epsg(store)
    if epsg:
        attrs["proj:code"] = epsg
    return attrs


def apply_geozarr(store: Path | str, *, root: str = DEFAULT_ROOT) -> dict[str, Any]:
    """Write the convention attributes and re-consolidate. Returns what was written.

    Idempotent: re-running produces the same attributes. Raises if the store is not
    readable, because silently skipping would leave a store that claims nothing.
    """
    import zarr

    path = Path(store)
    if not path.is_dir():
        msg = f"store not found: {path}"
        raise FileNotFoundError(msg)

    attrs = geozarr_attributes(path, root=root)
    group = zarr.open_group(str(path), mode="r+")
    group.attrs.update(attrs)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        zarr.consolidate_metadata(str(path))

    logger.info(
        "%s: GeoZarr attrs written (%d levels, proj=%s)",
        path.name,
        len(attrs.get("multiscales", {}).get("layout", [])),
        attrs.get("proj:code", "-"),
    )
    return attrs


def summarise(store: Path | str) -> dict[str, Any]:
    """Current GeoZarr state of a store, for reporting and tests."""
    import zarr

    group = zarr.open_group(str(store), mode="r")
    attrs = dict(group.attrs)
    conv = {c.get("name") for c in attrs.get("zarr_conventions", [])}
    layout = attrs.get("multiscales", {}).get("layout", [])
    return {
        "store": Path(store).name,
        "conventions": sorted(c for c in conv if c),
        "levels": [entry.get("asset") for entry in layout],
        "proj_code": attrs.get("proj:code"),
        "has_spatial_transform": "spatial:transform" in attrs,
    }


def load_layout(store: Path | str) -> list[dict[str, Any]]:
    """Read ``multiscales.layout`` directly, without opening any level."""
    import zarr

    group = zarr.open_group(str(store), mode="r")
    raw = group.attrs.get("multiscales")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, dict):
        return []
    layout = raw.get("layout")
    return layout if isinstance(layout, list) else []
