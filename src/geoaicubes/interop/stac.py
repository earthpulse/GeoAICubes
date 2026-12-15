"""STAC Item helpers for openEO ``load_stac`` experiments."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd
import pystac


def load_item(path: str | Path) -> pystac.Item:
    return pystac.Item.from_file(str(path))


def item_overview_rows(
    item: pystac.Item, *, asset_key: str | None = None
) -> list[tuple[str, Any]]:
    key = asset_key or next(iter(item.assets))
    asset = item.assets[key]
    asset_dict = asset.to_dict()
    band_meta = asset_dict.get("bands") or asset_dict.get("raster:bands") or []
    band_names = [b.get("name", b) for b in band_meta[:6]]
    if len(band_meta) > 6:
        band_names.append("...")
    return [
        ("id", item.id),
        ("collection", item.collection_id),
        ("proj", item.properties.get("proj:code")),
        (
            "time range",
            (
                item.properties.get("start_datetime"),
                item.properties.get("end_datetime"),
            ),
        ),
        (f"asset[{key}] href", asset.href),
        ("band names (sample)", band_names),
    ]


def item_overview_dataframe(
    item: pystac.Item, *, asset_key: str | None = None
) -> pd.DataFrame:
    rows = item_overview_rows(item, asset_key=asset_key)
    return pd.DataFrame(rows, columns=["field", "value"])


def _resolve_relative_link(
    href: str,
    *,
    rel: str,
    catalog_root: Path,
) -> str:
    if href.startswith(("http://", "https://", "file://", "/")):
        return href
    if rel in ("root", "parent", "collection"):
        return (catalog_root / href).resolve().as_posix()
    return (catalog_root / "items" / Path(href).name).resolve().as_posix()


def materialize_item_with_asset_hrefs(
    item: pystac.Item | Path,
    asset_hrefs: dict[str, str | Path],
    *,
    catalog_root: Path | None = None,
    out_dir: Path | None = None,
) -> Path:
    """Write Item JSON with concrete asset ``href`` values (e.g. local Zarr)."""
    if isinstance(item, Path):
        raw_path = item
        raw = json.loads(item.read_text())
        item_obj = pystac.Item.from_dict(raw)
    else:
        item_obj = item
        raw = item_obj.to_dict()
        raw_path = None

    cat = catalog_root
    if cat is None and raw_path is not None:
        if raw_path.parent.name == "items":
            cat = raw_path.parent.parent
        else:
            cat = raw_path.parent
    cat = (cat or Path.cwd()).resolve()

    for asset_key, href in asset_hrefs.items():
        if asset_key not in raw["assets"]:
            msg = f"Asset {asset_key!r} missing on Item {item_obj.id!r}."
            raise KeyError(msg)
        raw["assets"][asset_key]["href"] = Path(href).resolve().as_posix()

    target_dir = out_dir or Path(tempfile.mkdtemp(prefix="geoaicubes-interop-stac-"))
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{item_obj.id}.json"
    links: list[dict[str, Any]] = []
    for link in raw.get("links", []):
        href = _resolve_relative_link(link["href"], rel=link["rel"], catalog_root=cat)
        entry = {**link, "href": href}
        if link["rel"] == "self":
            entry["href"] = out_path.resolve().as_posix()
        links.append(entry)
    raw["links"] = links
    out_path.write_text(json.dumps(raw, indent=2))
    return out_path
