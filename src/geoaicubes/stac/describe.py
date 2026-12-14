"""Build a static STAC 1.1 catalog from Zarr stores (STAC discovery).

Deliberately **not** aware of this project's four demo stores. Everything that can be
read from a store is read from it; everything that cannot is an explicit argument. That
way adding a fifth cube later is a call, not a code change.

What a Zarr store can tell us
-----------------------------
* CRS - ``spatial_ref`` (``epsg_code``), then GeoZarr ``proj:code``, then WKT parsing
  (``io.inventory._crs_from_wkt``, which refuses engineering CRSs).
* Grid - GeoZarr ``spatial:transform``/``spatial:shape``/``spatial:bbox``, then the
  ``spatial_ref`` GeoTransform, then the coordinate arrays. All three agree for the
  optimised stores, so the ladder is a fallback chain rather than a guess.
* Pyramid layout - ``multiscales.layout`` (resolution per level, no level opened).
* Dimensions - every non-spatial dimension becomes a ``cube:dimensions`` entry;
  coordinate labels become ``values``.
* Bands - the band-like coordinate's labels, and per-band ``p2``/``p98`` from
  ``geoaicubes_stats`` (already written by ``optimise stats``) for the render stretch.
* Nodata - ``_FillValue``/``missing_value``/``nodata`` on the array.
* Datetime range - the ``time`` coordinate's valid values.

What it cannot know, and so must be told
----------------------------------------
``title``, ``description``, ``license``, ``provenance``, band ``common_name``s (``eo``
band names are a vocabulary, not a derivation), classification legends, and the public
base URLs. These are parameters with sensible fallbacks, never guesses presented as
fact - a wrong ``license`` or a wrong class legend is worse than a missing one.

The one thing that matters for interoperability
-----------------------------------------------
``multiscales.layout[].asset`` from ``io.geozarr`` names the base level ``"0"``, but the
array actually lives at ``<group>/data``. ``ol-stac`` (which STAC Browser uses to render
Zarr) resolves ``"0/data"`` against the consolidated metadata, finds nothing, and
silently drops the base level. ``_layout_levels`` therefore resolves each entry against
the store's real array paths instead of trusting the recorded name.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

STAC_VERSION = "1.1.0"
ZARR_MEDIA_TYPE = "application/vnd.zarr; version=3"

# Extension schema identifiers. Pinned per version because the identifier *is* the
# schema URL; bumping one is a metadata-only change.
EXT = {
    "datacube": "https://stac-extensions.github.io/datacube/v2.3.0/schema.json",
    "proj": "https://stac-extensions.github.io/projection/v2.1.0/schema.json",
    "raster": "https://stac-extensions.github.io/raster/v2.0.0/schema.json",
    "eo": "https://stac-extensions.github.io/eo/v2.0.0/schema.json",
    "cls": "https://stac-extensions.github.io/classification/v2.0.0/schema.json",
    "render": "https://stac-extensions.github.io/render/v2.1.0/schema.json",
    "wml": "https://stac-extensions.github.io/web-map-links/v1.3.0/schema.json",
    "mlm": "https://stac-extensions.github.io/mlm/v1.4.0/schema.json",
    "storage": "https://stac-extensions.github.io/storage/v2.0.0/schema.json",
}

# Labels that identify a band-like dimension, in the order we would rather trust them.
BAND_DIMS = ("bands", "band", "wavelength")
TIME_DIMS = ("time", "t", "Time", "datetime")
SPATIAL_DIMS = ("x", "X", "lon", "longitude")
SPATIAL_DIMS_Y = ("y", "Y", "lat", "latitude")

# eo:common_name is a closed vocabulary, so these are a lookup, not an inference.
_COMMON_NAMES = {
    "red": "red",
    "r": "red",
    "green": "green",
    "grn": "green",
    "g": "green",
    "blue": "blue",
    "blu": "blue",
    "b": "blue",
    "nir": "nir",
    "nir08": "nir08",
    "b8a": "nir08",
    "nir09": "nir09",
    "coastal": "coastal",
    "b01": "coastal",
    "b1": "coastal",
    "b02": "blue",
    "b2": "blue",
    "b03": "green",
    "b3": "green",
    "b04": "red",
    "b4": "red",
    "b05": "rededge",
    "b5": "rededge",
    "b06": "rededge",
    "b6": "rededge",
    "b07": "rededge",
    "b7": "rededge",
    "b08": "nir",
    "b8": "nir",
    "b11": "swir16",
    "b12": "swir22",
    "swir16": "swir16",
    "swir22": "swir22",
    "pan": "pan",
    "cirrus": "cirrus",
}


class StacError(RuntimeError):
    """A store cannot be described without more information from the caller."""


# --------------------------------------------------------------------------- grid


@dataclass(frozen=True)
class Grid:
    """Everything needed to place a raster in a STAC Item."""

    crs: str
    bbox: tuple[float, float, float, float]  # in ``crs``
    shape: tuple[int, int]  # (height, width)
    transform: tuple[float, ...]  # 9 elements, GDAL/rasterio order
    levels: tuple[tuple[int, float], ...] = ()  # (factor, metres per pixel)

    @property
    def resolution(self) -> float:
        return abs(self.transform[0])


def _from_gdal(gt: Sequence[float]) -> tuple[float, ...]:
    """GDAL ``[x0, dx, rotx, y0, roty, dy]`` -> rasterio-order 3x3 (flattened).

    Matches ``proj:transform`` order: ``[dx, rotx, x0, roty, dy, y0, 0, 0, 1]``.
    The two conventions differ in element order, not in meaning, and getting it wrong
    puts the origin where the pixel size belongs - which is how a store ends up
    claiming a 500 km pixel.
    """
    return (
        float(gt[1]),
        float(gt[2]),
        float(gt[0]),
        float(gt[4]),
        float(gt[5]),
        float(gt[3]),
        0.0,
        0.0,
        1.0,
    )


def _from_origin(x0: float, dx: float, y0: float, dy: float) -> tuple[float, ...]:
    """Corner-plus-spacing (the shape coordinates give us) -> the same 3x3."""
    return (float(dx), 0.0, float(x0), 0.0, float(dy), float(y0), 0.0, 0.0, 1.0)


def _bbox_from_transform(
    transform: Sequence[float], shape: Sequence[int]
) -> tuple[float, ...]:
    """``[minx, miny, maxx, maxy]`` from an affine and ``(height, width)``."""
    dx, x0, dy, y0 = transform[0], transform[2], transform[4], transform[5]
    height, width = int(shape[0]), int(shape[1])
    xs = (x0, x0 + dx * width)
    ys = (y0, y0 + dy * height)
    return (min(xs), min(ys), max(xs), max(ys))


def _crs_from_store(ds, root_attrs: Mapping[str, Any]) -> str | None:
    """EPSG code, from the most explicit source available."""
    from geoaicubes.io.inventory import extract_crs

    code = extract_crs(ds)
    if code:
        return code
    proj = root_attrs.get("proj:code")
    if isinstance(proj, str) and proj.strip():
        return proj.strip()
    return None


def _grid_from_spatial_ref(
    ds, root_attrs: Mapping[str, Any]
) -> tuple[tuple[float, ...], tuple[int, int]] | None:
    """Transform and shape from GeoZarr ``spatial`` attrs, else ``spatial_ref``."""
    transform = root_attrs.get("spatial:transform")
    shape = root_attrs.get("spatial:shape")
    if (
        isinstance(transform, Sequence)
        and len(transform) >= 6
        and isinstance(shape, Sequence)
        and len(shape) == 2
    ):
        # ``spatial:transform`` is already in rasterio order.
        affine = (*[float(v) for v in transform[:6]], 0.0, 0.0, 1.0)
        return affine, (int(shape[0]), int(shape[1]))
    if "spatial_ref" in ds:
        raw = ds["spatial_ref"].attrs.get("GeoTransform")
        if isinstance(raw, str):
            parts = raw.split()
            if len(parts) >= 6:
                try:
                    values = [float(p) for p in parts[:6]]
                except ValueError:
                    values = []
                height = int(ds.sizes.get("y", 0))
                width = int(ds.sizes.get("x", 0))
                if values and height and width:
                    return _from_gdal(values), (height, width)
    return None


def _grid_from_coords(ds) -> tuple[tuple[float, ...], tuple[int, int]] | None:
    x_name = next((c for c in SPATIAL_DIMS if c in ds.coords), None)
    y_name = next((c for c in SPATIAL_DIMS_Y if c in ds.coords), None)
    if not x_name or not y_name:
        return None
    xs = np.asarray(ds.coords[x_name].values, dtype="float64")
    ys = np.asarray(ds.coords[y_name].values, dtype="float64")
    if xs.size < 2 or ys.size < 2:
        return None
    dx = float(xs[1] - xs[0])
    dy = float(ys[1] - ys[0])
    # Coordinates are pixel centres, so step back half a pixel to the corner.
    affine = _from_origin(xs[0] - dx / 2, dx, ys[0] - dy / 2, dy)
    return affine, (int(ys.size), int(xs.size))


def _levels_from_layout(
    store: Path | str, root_attrs: Mapping[str, Any]
) -> tuple[tuple[int, float], ...]:
    """``(factor, resolution)`` per level, base first.

    Reads ``multiscales.layout`` only - no level is opened. Falls back to scanning
    ``overviews/L<n>`` groups for stores built before the convention existed.
    """
    layout = root_attrs.get("multiscales")
    if isinstance(layout, str):
        try:
            layout = json.loads(layout)
        except ValueError:
            layout = None
    entries = layout.get("layout") if isinstance(layout, dict) else None
    out: list[tuple[int, float]] = []
    if isinstance(entries, list) and entries:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            affine = entry.get("spatial:transform")
            if not isinstance(affine, Sequence) or len(affine) < 6:
                continue
            try:
                res = abs(float(affine[0]))
            except (TypeError, ValueError):
                continue
            if res <= 0:
                continue
            asset = str(entry.get("asset") or "")
            out.append((_factor_from_path(asset), res))
    if not out:
        from geoaicubes.io.store_cache import overview_groups

        try:
            groups = overview_groups(Path(store))
        except Exception:
            groups = []
        for group in groups:
            out.append((_factor_from_path(group), 0.0))
    return tuple(sorted(out, key=lambda item: item[0]))


def _factor_from_path(path: str) -> int:
    for part in reversed(path.split("/")):
        if part.startswith("L") and part[1:].isdigit():
            return int(part[1:])
        if part.isdigit() and int(part) > 0:
            return int(part)
    return 1


def read_grid(store: Path | str) -> Grid:
    """CRS, extent, shape and pyramid levels for one store."""
    import xarray as xr

    path = Path(store)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        root_attrs = dict(ds.attrs)
        crs = _crs_from_store(ds, root_attrs)
        placed = _grid_from_spatial_ref(ds, root_attrs) or _grid_from_coords(ds)
        if not placed:
            msg = (
                f"{path.name}: no geotransform, spatial:* attributes or x/y coordinates"
            )
            raise StacError(msg)
        transform, shape = placed
        levels = _levels_from_layout(path, root_attrs)
    if not crs:
        msg = (
            f"{path.name}: CRS could not be determined. STAC requires it - pass "
            "crs='EPSG:xxxx' or fix spatial_ref in the store."
        )
        raise StacError(msg)
    return Grid(
        crs=crs,
        bbox=_bbox_from_transform(transform, shape),
        shape=shape,
        transform=transform,
        levels=levels,
    )


# ----------------------------------------------------------------------- dimensions


def _iso(value: Any) -> str:
    import pandas as pd

    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert("UTC").isoformat().replace("+00:00", "Z")


def read_dimensions(ds, *, variable: str = "data") -> dict[str, dict[str, Any]]:
    """``cube:dimensions`` for every dimension that is not one of the two spatial axes.

    Spatial axes are described from the grid instead, so they are skipped here; the
    caller re-inserts them. Shapes follow the datacube extension: only ``spatial`` uses
    ``axis``, and a temporal dimension requires an ``extent``.
    """
    out: dict[str, dict[str, Any]] = {}
    for name, size in ds.sizes.items():
        if name in SPATIAL_DIMS or name in SPATIAL_DIMS_Y:
            continue
        coord = ds.coords.get(name)
        if name in TIME_DIMS:
            entry: dict[str, Any] = {"type": "temporal", "extent": [None, None]}
            if coord is not None:
                import pandas as pd

                values = pd.to_datetime(coord.values, errors="coerce")
                valid = values[~pd.isna(values)]
                if len(valid):
                    entry["extent"] = [_iso(valid[0]), _iso(valid[-1])]
                    # Small temporal axes are cheap to enumerate, and the labels
                    # are what a client needs to step through acquisitions.
                    if len(valid) <= 512:
                        entry["values"] = [_iso(v) for v in valid]
        else:
            # Bands are ``other``: the extension has no ``bands`` dimension type, and
            # anything non-``spatial`` must not carry ``axis``.
            entry = {"type": "other"}
            if coord is not None:
                labels = [_label(v) for v in np.asarray(coord.values)]
                entry["values"] = labels
                if name in BAND_DIMS:
                    entry["description"] = "Band labels, in storage order"
        entry["count"] = len(entry["values"]) if "values" in entry else int(size)
        out[name] = entry
    return out


def variable_dims(ds, *, variable: str = "data") -> list[str]:
    """The array's dimension names in storage order, for ``cube:variables``."""
    if variable in ds:
        return [str(d) for d in ds[variable].dims]
    return [str(d) for d in ds.sizes]


def _label(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    if isinstance(value, np.bytes_):
        return value.tobytes().decode(errors="replace")
    if isinstance(value, np.generic):
        return str(value.item())
    return str(value)


# --------------------------------------------------------------------------- bands


@dataclass(frozen=True)
class BandInfo:
    """One band of a store: label, dtype, nodata, and the measured display stretch."""

    index: int
    label: str
    dtype: str
    nodata: float | int | str | None = None
    p2: float | None = None
    p98: float | None = None
    #: Set by the caller's ``classes`` legend; a blank label does not make a store
    #: categorical: a class raster can still label its single band.
    categorical: bool = False

    @property
    def common_name(self) -> str | None:
        return _COMMON_NAMES.get(self.label.strip().lower())

    def rescale(self) -> tuple[float, float] | None:
        if self.categorical:
            return None
        if self.p2 is None or self.p98 is None or self.p98 <= self.p2:
            return None
        return (self.p2, self.p98)


def _nodata_of(da) -> float | int | str | None:
    for source in (da.attrs, da.encoding):
        for key in ("_FillValue", "missing_value", "nodata"):
            value = source.get(key)
            if value is None:
                continue
            if isinstance(value, (np.floating, float)):
                return "nan" if np.isnan(value) else float(value)
            if isinstance(value, (np.integer, int)):
                return int(value)
            if isinstance(value, str):
                return (
                    value.lower() if value.lower() in {"nan", "inf", "-inf"} else value
                )
    return None


def read_bands(
    store: Path | str,
    *,
    variable: str = "data",
    nodata: float | int | str | None = None,
    classes: Mapping[int, str] | None = None,
) -> list[BandInfo]:
    """Per-band metadata, using the measured percentiles ``optimise stats`` wrote."""
    import xarray as xr

    from geoaicubes.io.stats import read_stats

    path = Path(store)
    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        if variable not in ds:
            msg = f"{path.name}: no variable {variable!r}; found {sorted(ds.data_vars)}"
            raise StacError(msg)
        da = ds[variable]
        band_dim = next((d for d in BAND_DIMS if d in da.dims), None)
        labels = (
            [_label(v) for v in np.asarray(ds.coords[band_dim].values)]
            if band_dim and band_dim in ds.coords
            else [""] * (int(da.sizes[band_dim]) if band_dim else 1)
        )
        measured = read_stats(da)
        dtype = str(da.dtype)
        resolved_nodata = nodata if nodata is not None else _nodata_of(da)
    count = len(labels) if band_dim else 1
    categorical = bool(classes) and count == 1
    bands: list[BandInfo] = []
    for index in range(count):
        stretch = measured.get(index)
        bands.append(
            BandInfo(
                index=index,
                label=labels[index] if index < len(labels) else "",
                dtype=dtype,
                nodata=resolved_nodata,
                p2=stretch[0] if stretch else None,
                p98=stretch[1] if stretch else None,
                categorical=categorical,
            )
        )
    return bands


# -------------------------------------------------------------------------- inputs


@dataclass
class StoreSpec:
    """A Zarr store to describe, plus the facts a store cannot carry itself.

    Only ``id`` and ``path`` are required. Everything else defaults to something
    defensible so a first cut works, and can be overridden when ICGC freezes the demo
    metadata (G1).
    """

    id: str
    path: Path | str
    title: str | None = None
    description: str | None = None
    variable: str = "data"
    #: Asset key in the Item. ``data`` matches the zarr array name.
    asset_key: str = "data"
    license: str = "other"
    #: Free-form provenance, e.g. "ICGC GeoDataCubes, orthophoto 2024+2025 merged".
    provenance: str | None = None
    #: Overrides the datetime derived from the ``time`` coordinate.
    datetime: str | None = None
    start_datetime: str | None = None
    end_datetime: str | None = None
    #: Class legend for categorical stores: ``{class_value: human label}``.
    classes: Mapping[int, str] | None = None
    #: Overrides the array's ``_FillValue``. Needed when the metadata and the data
    #: disagree - the demo nDSM advertises NaN but stores ``-9999``.
    nodata: float | int | str | None = None
    #: Per-class colour hints (``#RRGGBB``), keyed like ``classes``.
    colors: Mapping[int, str] | None = None
    #: Band label -> ``eo:common_name`` overrides, for labels the table does not know.
    common_names: Mapping[str, str] | None = None
    #: Band labels in RGB order for the default render. Inferred when it can be.
    rgb_bands: Sequence[str] | None = None
    platform: str | None = None
    instrument: str | None = None
    collection: str | None = None
    extra_properties: dict[str, Any] = field(default_factory=dict)
    #: Extra links (``rel``/``href``/``title``), e.g. the ICGC origin page.
    links: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CatalogSpec:
    """Root catalog identity, plus how its URLs should be written.

    All three URLs are optional, and the default - none of them - produces a catalog
    with *relative* document links. That is deliberate: an artefact with
    ``http://localhost:8000`` baked into it is only correct on one machine, whereas
    relative links work on localhost, staging and the public deployment unchanged.
    """

    id: str
    title: str
    description: str
    #: Public catalog URL including ``/api/v1/stac``. ``None`` keeps links relative.
    #: Set it when the catalog is served from a different host than the documents,
    #: which the ``xyz`` map links then need to be absolute.
    base_url: str | None = None
    #: HTTP prefix for Zarr ``assets[].href``. ``None`` falls back to ``s3_uri_for``.
    data_base_url: str | None = None
    #: Returns an ``s3://`` URI for a store **filename**, used when no HTTP prefix is
    #: configured. Takes the basename, because the store id may be a friendly label.
    s3_uri_for: Callable[[str], str] | None = None
    collection_id: str = "geoaicubes-demo"
    collection_title: str | None = None
    collection_description: str | None = None
    license: str = "other"
    #: Where ``/tiles/zarr`` is mounted, for the ``xyz`` web-map links.
    tiles_base_url: str | None = None
