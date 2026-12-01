"""Build STAC 1.1 Items, a Collection and a root Catalog from ``describe`` output.

Split from ``describe`` so the "read the store" half and the "write the JSON" half
can be tested separately: the reader has to open Zarr, the writer is pure.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from geoaicubes.stac.describe import (
    EXT,
    STAC_VERSION,
    ZARR_MEDIA_TYPE,
    BandInfo,
    CatalogSpec,
    Grid,
    StoreSpec,
)

logger = logging.getLogger(__name__)

DATA_ROLE = ["data"]
TILE_MATRIX_SET = "WebMercatorQuad"


# ------------------------------------------------------------------------ geometry


def footprint(grid: Grid) -> dict[str, Any]:
    """Item geometry in WGS84: the grid's four corners.

    Only the corners are projected. An affine grid's edges are straight in its own CRS
    and can bow slightly once reprojected; over a demo AOI that is metres, and STAC asks
    for a footprint, not a survey boundary. Densifying would matter for very large or
    high-latitude extents.
    """
    from pyproj import Transformer

    minx, miny, maxx, maxy = grid.bbox
    ring_xy = [(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)]
    if grid.crs.upper() in {"EPSG:4326", "EPSG:CRS84", "OGC:CRS84"}:
        ring = [[round(x, 7), round(y, 7)] for x, y in ring_xy]
    else:
        transformer = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
        ring = [
            [round(x, 7), round(y, 7)]
            for x, y in (transformer.transform(*point) for point in ring_xy)
        ]
    return {"type": "Polygon", "coordinates": [ring]}


def bbox_4326(geometry: Mapping[str, Any]) -> list[float]:
    ring = geometry["coordinates"][0]
    xs = [point[0] for point in ring]
    ys = [point[1] for point in ring]
    return [min(xs), min(ys), max(xs), max(ys)]


def _centroid(geometry: Mapping[str, Any]) -> dict[str, float]:
    ring = geometry["coordinates"][0][:-1]
    return {
        "lon": round(sum(p[0] for p in ring) / max(1, len(ring)), 6),
        "lat": round(sum(p[1] for p in ring) / max(1, len(ring)), 6),
    }


# --------------------------------------------------------------------------- links


@dataclass(frozen=True)
class LinkContext:
    """How to write every URL in the catalog.

    Two rules, and they are not the same rule:

    * **Documents** (``self``/``root``/``child``/``item`` links, asset hrefs) may be
      relative. ``stac-js`` resolves them against the document's own URL, and STAC
      Browser derives ``catalogUrl`` from the root link, so relative paths make one
      committed artefact correct on localhost, staging and production alike.
    * The ``xyz`` web-map link is handed to OpenLayers **as written** - STAC Browser
      never absolutises it - so it has to be absolute, or same-origin and root-relative.

    ``origin`` empty means relative documents. ``tiles_origin`` may then be ``""`` to
    emit root-relative tile URLs, which work whenever the browser, the catalog and the
    tiler share a host - the normal case for the API-served catalog.
    """

    origin: str = ""
    stac_path: str = "/api/v1/stac"
    tiles_origin: str = ""
    tiles_path: str = "/tiles/zarr/tiles"
    data_href: str = ""

    @property
    def absolute(self) -> bool:
        return bool(self.origin)

    def document(self, path: str) -> str:
        """URL of a catalog document, e.g. ``items/x.json``."""
        leaf = path.lstrip("/")
        return f"{self.origin}{self.stac_path}/{leaf}" if self.absolute else leaf

    def tiles(self) -> str:
        return f"{self.tiles_origin}{self.tiles_path}"


def link_context(
    *,
    base_url: str | None = None,
    tiles_base_url: str | None = None,
    data_base_url: str | None = None,
) -> LinkContext:
    """Derive a :class:`LinkContext` from the configured public URLs.

    ``base_url`` is the public catalog URL *including* ``/api/v1/stac``. When it is
    ``None`` the catalog is host-relative and ``tiles_base_url``/``data_base_url`` are
    expected to be root-relative prefixes (or a full URL, for a separately hosted
    tiler or published cubes).
    """
    if base_url:
        origin = base_url.rstrip("/").removesuffix("/api/v1/stac")
        default_tiles = f"{origin}/tiles/zarr/tiles"
        default_data = f"{origin}/data"
        return LinkContext(
            origin=origin,
            tiles_origin=""
            if (tiles_base_url or default_tiles).startswith("/")
            else origin,
            tiles_path=(tiles_base_url or default_tiles)
            .removeprefix(origin)
            .rstrip("/"),
            data_href=data_base_url or default_data,
        )
    return LinkContext(
        origin="",
        tiles_origin="",
        tiles_path=(tiles_base_url or "/tiles/zarr/tiles").rstrip("/"),
        data_href=data_base_url or "",
    )


# --------------------------------------------------------------------------- tiles


def tile_link(
    grid: Grid,
    *,
    tiles_base: str,
    store_id: str,
    spec: StoreSpec,
    bands: Sequence[BandInfo],
    selected: Sequence[BandInfo],
    time_value: str | None = None,
    has_time: bool = False,
    level: str | None = None,
    title: str = "TiTiler XYZ (auto level)",
    render_id: str | None = None,
) -> dict[str, Any] | None:
    """A ``rel: xyz`` web-map link for the store's default visualisation.

    This is the path STAC Browser renders reliably today: ``ol-stac`` consumes a
    ``{z}/{x}/{y}`` template directly, while client-side GeoZarr rendering of these
    stores is still affected by the base-level naming issue in ``io.geozarr``.
    ``auto_level=true`` lets the API pick the pyramid level from the zoom.

    ``url=`` carries the **store id**, not an absolute URL. The tiler resolves it
    server-side against whatever storage it is configured with, so the same template
    works on localhost, on a public deployment and against an object store - and the
    published catalog does not advertise where the bytes physically live.
    """
    if not selected or not store_id:
        return None
    labelled = any(b.label for b in bands)
    dim = "bands" if labelled else None

    parts: list[str] = []
    if dim:
        parts.extend(f"&sel={dim}={quote(b.label, safe='')}" for b in selected)
    # The tiler only accepts a 2-D or 3-D array, so a store with a time axis must be
    # pinned to one acquisition. A store without one must not be given a ``time``
    # selector or the request fails on the missing dimension.
    if time_value and has_time:
        parts.append(f"&sel=time={quote(str(time_value), safe=':')}")

    bidx = "".join(f"&bidx={n}" for n in range(1, len(selected) + 1))
    pairs = [b.rescale() for b in selected]
    if all(pairs):
        rescale = "&rescale=".join(
            [
                "",
                *[
                    f"{lo:g},{hi:g}"
                    for lo, hi in pairs
                    if lo is not None and hi is not None
                ],
            ]
        )
    else:
        rescale = ""

    href = (
        f"{tiles_base.rstrip('/')}/{TILE_MATRIX_SET}/{{z}}/{{x}}/{{y}}.png"
        f"?url={quote(store_id, safe='')}"
        f"&variable={quote(spec.variable, safe='')}"
        f"{''.join(parts)}{bidx}{rescale}"
        f"&coord_crs={quote(grid.crs, safe='')}&auto_level=true"
    )
    if level:
        href += f"&group={quote(level, safe='')}"
    link: dict[str, Any] = {
        "rel": "xyz",
        "href": href,
        "type": "image/png",
        "title": title,
    }
    if render_id:
        # Required when both the render and web-map-links extensions are declared:
        # the render schema then insists a web-map link name the render it shows.
        link["render"] = render_id
    return link


# -------------------------------------------------------------------------- assets


def _slug(text: str) -> str:
    cleaned = "".join(c.lower() if c.isalnum() else "-" for c in text)
    return "-".join(part for part in cleaned.split("-") if part)[:48]


def band_objects(
    bands: Sequence[BandInfo], spec: StoreSpec
) -> list[dict[str, Any]] | None:
    """STAC 1.1 ``bands`` - the successor to ``eo:bands`` / ``raster:bands``."""
    out: list[dict[str, Any]] = []
    for band in bands:
        entry: dict[str, Any] = {"name": band.label or spec.variable}
        common = (spec.common_names or {}).get(band.label) or band.common_name
        if common:
            entry["eo:common_name"] = common
        if band.nodata is not None:
            entry["nodata"] = band.nodata
        entry["data_type"] = band.dtype
        stretch = band.rescale()
        if stretch:
            entry["statistics"] = {"minimum": stretch[0], "maximum": stretch[1]}
        if spec.classes and band.categorical:
            entry["classification:classes"] = [
                {
                    "value": int(value),
                    "name": _slug(title) or f"class-{value}",
                    "title": title,
                    **(
                        {"color_hint": spec.colors[value].lstrip("#").upper()}
                        if spec.colors and value in spec.colors
                        else {}
                    ),
                }
                for value, title in sorted(spec.classes.items())
            ]
        out.append(entry)
    return out or None


def _pick_visual(bands: Sequence[BandInfo], spec: StoreSpec) -> list[BandInfo]:
    """Bands to render: explicit override, else RGB by common name, else just one."""
    if spec.rgb_bands:
        picked = [b for name in spec.rgb_bands for b in bands if b.label == name]
        if len(picked) == len(spec.rgb_bands):
            return picked
    by_common = {b.common_name: b for b in bands if b.common_name}
    if {"red", "green", "blue"} <= set(by_common):
        return [by_common["red"], by_common["green"], by_common["blue"]]
    if spec.classes:
        return list(bands[:1])
    return list(bands[:3]) if len(bands) >= 3 else list(bands[:1])


def _band_indices(bands: Sequence[BandInfo], selected: Sequence[BandInfo]) -> list[int]:
    """1-based band positions, matching GDAL/rio-tiler/titiler convention.

    The render spec text allows band *names* in ``bidx``, but the published v2.1
    JSON Schema constrains it to numbers, so names would fail validation. Positions are
    unambiguous for a single asset and every renderer understands them.
    """
    position = {id(band): index + 1 for index, band in enumerate(bands)}
    return [position[id(band)] for band in selected if id(band) in position]


def render_block(
    bands: Sequence[BandInfo], spec: StoreSpec, selected: Sequence[BandInfo]
) -> dict[str, Any] | None:
    """A ``renders`` entry describing the default visualisation of this asset.

    Returned *without* the ``assets`` key: the render extension wants ``assets`` on an
    Item-level render (and forbids it on an asset-level one), so the two callers add it
    to suit the placement.
    """
    if not selected:
        return None
    if spec.classes and len(selected) == 1 and selected[0].categorical:
        stops = [
            {
                "value": int(value),
                "color": (spec.colors or {}).get(value, "#808080"),
                **({"title": title} if title else {}),
            }
            for value, title in sorted(spec.classes.items())
        ]
        return {
            "title": "Classes",
            "colormap": {"type": "match", "stops": stops},
        }

    names = [b.label or spec.variable for b in selected]
    block: dict[str, Any] = {
        "title": "Visual" if len(selected) > 1 else (names[0] or spec.variable),
        # Flat list of 1-based band positions, as render v2.1's schema requires.
        "bidx": _band_indices(bands, selected),
    }
    stretched = [list(b.rescale()) for b in selected if b.rescale()]
    if stretched:
        block["rescale"] = stretched
    if len(selected) == 1:
        block["colormap_name"] = "viridis"
    return block


def build_asset(
    grid: Grid, spec: StoreSpec, bands: Sequence[BandInfo], *, store_href: str
) -> dict[str, Any]:
    asset: dict[str, Any] = {
        "href": store_href,
        "type": ZARR_MEDIA_TYPE,
        "title": "Optimised Zarr (GeoZarr multiscales)"
        if grid.levels
        else "Zarr store",
        "roles": DATA_ROLE,
        "proj:code": grid.crs,
        "proj:shape": [int(grid.shape[0]), int(grid.shape[1])],
        "proj:transform": list(grid.transform),
        "proj:bbox": list(grid.bbox),
        "raster:spatial_resolution": grid.resolution,
    }
    band_meta = band_objects(bands, spec)
    if band_meta:
        asset["bands"] = band_meta
    return asset


# ---------------------------------------------------------------------------- item


def _datetimes(
    spec: StoreSpec, dims: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    if spec.datetime:
        return {"datetime": spec.datetime}
    temporal = next((d for d in dims.values() if d.get("type") == "temporal"), None)
    extent = (temporal or {}).get("extent") or [None, None]
    start = spec.start_datetime or extent[0]
    end = spec.end_datetime or extent[1]
    if not start:
        msg = (
            f"{spec.id}: the store has no time coordinate, so the Item needs an "
            "explicit datetime=... (a single instant) or start_datetime=/end_datetime=."
        )
        raise ValueError(msg)
    if not end or start == end:
        return {"datetime": start}
    return {"datetime": None, "start_datetime": start, "end_datetime": end}


def _epsg(crs: str) -> int | str:
    code = crs.split(":")[-1]
    return int(code) if code.isdigit() else crs


def cube_dimensions(
    grid: Grid, dims: Mapping[str, Mapping[str, Any]], *, variable: str
) -> dict[str, Any]:
    """``cube:dimensions`` with the spatial axes taken from the grid, not the coords."""
    minx, miny, maxx, maxy = grid.bbox
    out: dict[str, Any] = {
        "x": {
            "type": "spatial",
            "axis": "x",
            "extent": [minx, maxx],
            "step": abs(grid.transform[0]),
            "reference_system": _epsg(grid.crs),
        },
        "y": {
            "type": "spatial",
            "axis": "y",
            "extent": [miny, maxy],
            "step": abs(grid.transform[4]),
            "reference_system": _epsg(grid.crs),
        },
    }
    for name, entry in dims.items():
        out[name] = dict(entry)
    return out


def build_item(
    grid: Grid,
    spec: StoreSpec,
    bands: Sequence[BandInfo],
    dims: Mapping[str, Mapping[str, Any]],
    *,
    variable: str,
    links: LinkContext,
    store_href: str,
    variable_dims: Sequence[str] | None = None,
    collection_id: str,
    geometry: Mapping[str, Any] | None = None,
    extra_extensions: Sequence[str] = (),
) -> dict[str, Any]:
    geom = dict(geometry) if geometry else footprint(grid)
    selection = _pick_visual(bands, spec)
    render = render_block(bands, spec, selection)
    datetimes = _datetimes(spec, dims)
    # The instant the xyz link renders: the Item's own datetime, or the start of its
    # range. Without it a time-series store cannot be tiled at all.
    tile_time = datetimes.get("datetime") or datetimes.get("start_datetime")

    props: dict[str, Any] = {
        "title": spec.title or spec.id,
        "description": spec.description or f"Zarr cube {spec.id}",
    }
    props.update(datetimes)
    props["proj:code"] = grid.crs
    props["proj:shape"] = [int(grid.shape[0]), int(grid.shape[1])]
    props["proj:transform"] = list(grid.transform)
    props["proj:bbox"] = list(grid.bbox)
    props["proj:centroid"] = _centroid(geom)
    props["gsd"] = grid.resolution
    if spec.platform:
        props["platform"] = spec.platform
    if spec.instrument:
        props["instruments"] = [spec.instrument]
    if spec.provenance:
        props["providers"] = [
            {
                "name": "ICGC",
                "roles": ["producer", "licensor"],
                "url": "https://www.icgc.cat",
            },
            {
                "name": "EarthPulse",
                "roles": ["processor"],
                "description": spec.provenance,
            },
        ]
    props["cube:dimensions"] = cube_dimensions(grid, dims, variable=variable)
    props["cube:variables"] = {
        variable: {
            "type": "data",
            "dimensions": list(variable_dims) if variable_dims else ["y", "x"],
        }
    }
    if render:
        # Item-level renders target this one asset and therefore need ``assets``.
        props["renders"] = {"visual": {"assets": [spec.asset_key], **render}}
    props.update(spec.extra_properties)

    extensions = {EXT["datacube"], EXT["proj"], EXT["raster"], *extra_extensions}
    if render:
        extensions.add(EXT["render"])
    if any(b.common_name for b in bands) or spec.common_names:
        extensions.add(EXT["eo"])
    if spec.classes:
        extensions.add(EXT["cls"])

    asset = build_asset(grid, spec, bands, store_href=store_href)
    if render:
        # The same block on the asset, minus ``assets``: at asset level the render
        # applies to that asset and naming it again is a validation error.
        asset["renders"] = {"visual": dict(render)}

    item_links = [
        {
            "rel": "self",
            "href": links.document(f"items/{spec.id}.json"),
            "type": "application/geo+json",
        },
        {
            "rel": "root",
            "href": links.document("catalog.json"),
            "type": "application/json",
        },
        {
            "rel": "parent",
            "href": links.document("collection.json"),
            "type": "application/json",
        },
        {
            "rel": "collection",
            "href": links.document("collection.json"),
            "type": "application/json",
        },
    ]
    tile = tile_link(
        grid,
        tiles_base=links.tiles(),
        store_id=spec.id if spec.id.endswith(".zarr") else f"{spec.id}.zarr",
        spec=spec,
        bands=bands,
        selected=selection,
        time_value=tile_time,
        has_time=any(d.get("type") == "temporal" for d in dims.values()),
        render_id="visual" if render else None,
    )
    if tile:
        item_links.append(tile)
        extensions.add(EXT["wml"])
    item_links.extend(spec.links)

    return {
        "type": "Feature",
        "stac_version": STAC_VERSION,
        "stac_extensions": sorted(extensions),
        "id": spec.id,
        # STAC 1.1: required alongside a rel=collection link, prohibited without one.
        "collection": collection_id,
        "geometry": geom,
        "bbox": bbox_4326(geom),
        "properties": {
            k: v for k, v in props.items() if v is not None or k == "datetime"
        },
        "assets": {spec.asset_key: asset},
        "links": item_links,
    }


# ---------------------------------------------------------------------- collection


def build_collection(
    catalog: CatalogSpec,
    items: Sequence[Mapping[str, Any]],
    *,
    links: LinkContext,
    item_ids: Sequence[str],
) -> dict[str, Any]:
    if not items:
        msg = "a collection needs at least one item"
        raise ValueError(msg)

    boxes = [item["bbox"] for item in items]
    starts = [
        item["properties"].get("start_datetime") or item["properties"]["datetime"]
        for item in items
    ]
    ends = [
        item["properties"].get("end_datetime") or item["properties"]["datetime"]
        for item in items
    ]

    summaries: dict[str, Any] = {}
    gsds = sorted({i["properties"]["gsd"] for i in items if "gsd" in i["properties"]})
    if gsds:
        summaries["gsd"] = {"minimum": gsds[0], "maximum": gsds[-1]}
    platforms = sorted(
        {i["properties"]["platform"] for i in items if "platform" in i["properties"]}
    )
    if platforms:
        summaries["platform"] = platforms

    return {
        "type": "Collection",
        "stac_version": STAC_VERSION,
        # Only what the document actually uses: a Collection here has no cube:* fields,
        # and declaring an extension the document does not implement fails validation.
        "stac_extensions": [],
        "id": catalog.collection_id,
        "title": catalog.collection_title or catalog.title,
        "description": catalog.collection_description or catalog.description,
        "license": catalog.license,
        "extent": {
            "spatial": {
                "bbox": [
                    [
                        min(b[0] for b in boxes),
                        min(b[1] for b in boxes),
                        max(b[2] for b in boxes),
                        max(b[3] for b in boxes),
                    ]
                ]
            },
            "temporal": {"interval": [[min(starts), max(ends)]]},
        },
        **({"summaries": summaries} if summaries else {}),
        "links": [
            {
                "rel": "self",
                "href": links.document("collection.json"),
                "type": "application/json",
            },
            {
                "rel": "root",
                "href": links.document("catalog.json"),
                "type": "application/json",
            },
            {
                "rel": "parent",
                "href": links.document("catalog.json"),
                "type": "application/json",
            },
            *(
                {
                    "rel": "item",
                    "href": links.document(f"items/{item_id}.json"),
                    "type": "application/geo+json",
                }
                for item_id in item_ids
            ),
        ],
    }


def build_catalog(
    catalog: CatalogSpec,
    *,
    links: LinkContext,
    collection_title: str | None = None,
) -> dict[str, Any]:
    """Root Catalog. No ``conformsTo``: that key is what marks a STAC API."""
    return {
        "type": "Catalog",
        "stac_version": STAC_VERSION,
        "id": catalog.id,
        "title": catalog.title,
        "description": catalog.description,
        "links": [
            {
                "rel": "self",
                "href": links.document("catalog.json"),
                "type": "application/json",
            },
            {
                "rel": "root",
                "href": links.document("catalog.json"),
                "type": "application/json",
            },
            {
                "rel": "child",
                "href": links.document("collection.json"),
                "type": "application/json",
                "title": collection_title or catalog.collection_title or catalog.title,
            },
        ],
    }


# ------------------------------------------------------------------------- writing


def write_json(path: Path, document: Mapping[str, Any]) -> Path:
    """Write one STAC document, stripping the private ``_``-prefixed keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = {k: v for k, v in document.items() if not k.startswith("_")}
    path.write_text(
        json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return path
