"""End-to-end: describe stores, build documents, write a static catalog tree.

The public surface is :func:`build_catalog_tree`. The CLI is a thin Typer wrapper over
it, and so is anything else that wants a catalog - the notebook, a test, a future
publish step for EOTDL.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from geoaicubes.stac.build import (
    build_catalog,
    build_collection,
    build_item,
    write_json,
)
from geoaicubes.stac.describe import (
    BandInfo,
    CatalogSpec,
    Grid,
    StacError,
    StoreSpec,
)

logger = logging.getLogger(__name__)


@dataclass
class ItemDescription:
    """A store that has been read, plus the documents derived from it."""

    spec: StoreSpec
    grid: Grid
    bands: list[BandInfo]
    dimensions: dict[str, Any]
    variable_dims: list[str]
    store_href: str


@dataclass
class CatalogResult:
    """What was written, for the CLI to report and tests to assert on."""

    root: Path
    catalog: Path
    collection: Path
    items: dict[str, Path] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)

    @property
    def written(self) -> list[Path]:
        return [self.catalog, self.collection, *self.items.values()]


def store_href(base: str, store: Path | str, *, prefix: str | None = None) -> str:
    """Public URL of a store directory, POSIX-style and always slash-terminated."""
    leaf = Path(store).name
    if prefix:
        leaf = f"{prefix.strip('/')}/{leaf}"
    return f"{base.rstrip('/')}/{leaf}/"


def describe_store(
    spec: StoreSpec,
    *,
    data_base_url: str,
    prefix: str | None = None,
) -> ItemDescription:
    """Read every inferable field from one store.

    Raises :class:`StacError` when a store cannot be placed or has no CRS - both are
    facts STAC requires and a store cannot fabricate.
    """
    path = Path(spec.path)
    if not path.exists():
        msg = f"{spec.id}: no such store {path}"
        raise FileNotFoundError(msg)

    from geoaicubes.stac.describe import (
        read_bands,
        read_dimensions,
        read_grid,
        variable_dims,
    )

    grid = read_grid(path)
    bands = read_bands(
        path, variable=spec.variable, nodata=spec.nodata, classes=spec.classes
    )

    import xarray as xr

    with xr.open_zarr(path, consolidated=True, chunks=None) as ds:
        dims = read_dimensions(ds, variable=spec.variable)
        order = variable_dims(ds, variable=spec.variable)

    logger.info(
        "%s: %s %s, %d level(s), %d band(s)",
        spec.id,
        grid.crs,
        grid.shape,
        len(grid.levels),
        len(bands),
    )
    return ItemDescription(
        spec=spec,
        grid=grid,
        bands=bands,
        dimensions=dims,
        variable_dims=order,
        store_href=store_href(data_base_url, path, prefix=prefix),
    )


def build_catalog_tree(
    catalog: CatalogSpec,
    stores: Sequence[StoreSpec],
    output: Path | str,
    *,
    data_prefix: str | None = None,
    strict: bool = True,
) -> CatalogResult:
    """Write ``catalog.json``, ``collection.json`` and one Item per store.

    ``strict=False`` records stores that failed to describe in
    :attr:`CatalogResult.skipped` and carries on, which is what a "regenerate
    everything" run wants. ``strict=True`` (the default) raises, because a catalog
    silently missing a store is worse than a failed build.
    """
    root = Path(output)
    base = catalog.base_url.rstrip("/")
    root_href = f"{base}/catalog.json"
    collection_href = f"{base}/collection.json"

    descriptions: list[ItemDescription] = []
    result = CatalogResult(
        root=root,
        catalog=root / "catalog.json",
        collection=root / "collection.json",
    )
    for spec in stores:
        try:
            descriptions.append(
                describe_store(
                    spec, data_base_url=catalog.data_base_url, prefix=data_prefix
                )
            )
        except (StacError, FileNotFoundError, KeyError) as exc:
            if strict:
                raise
            logger.warning("%s: skipped (%s)", spec.id, exc)
            result.skipped[spec.id] = str(exc)

    if not descriptions:
        msg = "nothing to write: no store could be described"
        raise StacError(msg)

    items: list[dict[str, Any]] = []
    for described in descriptions:
        item_href = f"{base}/items/{described.spec.id}.json"
        item = build_item(
            described.grid,
            described.spec,
            described.bands,
            described.dimensions,
            variable=described.spec.variable,
            variable_dims=described.variable_dims,
            collection_id=catalog.collection_id,
            item_href=item_href,
            store_href=described.store_href,
            collection_href=collection_href,
            root_href=root_href,
            tiles_base=catalog.tiles_base_url,
        )
        items.append(item)
        result.items[described.spec.id] = write_json(
            root / "items" / f"{described.spec.id}.json", item
        )

    collection = build_collection(
        catalog,
        items,
        item_links=[f"{base}/items/{item['id']}.json" for item in items],
        collection_href=collection_href,
        root_href=root_href,
    )
    write_json(result.collection, collection)
    write_json(
        result.catalog,
        build_catalog(
            catalog,
            root_href=root_href,
            collection_href=collection_href,
        ),
    )
    logger.info("wrote %d item(s) under %s", len(items), root)
    return result


def summarise(result: CatalogResult) -> str:
    lines = [f"catalog:    {result.catalog}", f"collection: {result.collection}"]
    for item_id, path in result.items.items():
        lines.append(f"item:       {path.name}  ({item_id})")
    for item_id, reason in result.skipped.items():
        lines.append(f"skipped:    {item_id}  ({reason})")
    return "\n".join(lines)


__all__ = [
    "CatalogResult",
    "ItemDescription",
    "build_catalog_tree",
    "describe_store",
    "store_href",
    "summarise",
]
