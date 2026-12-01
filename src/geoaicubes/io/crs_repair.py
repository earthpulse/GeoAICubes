"""Repair CRS metadata in a Zarr store without touching array data.

The demo ``nDSM`` store declares itself with ``LOCAL_CS["ETRS89 / UTM zone 31N", ...]``.
``LocalCS`` is an *engineering* CRS: no datum, no ellipsoid, no authority. The name
suggests UTM 31N but the type says otherwise, and PROJ refuses to transform to or from
it:

    rasterio._err.CPLE_NotSupportedError:
      Cannot find coordinate operations from 'EPSG:3857' to
      { "type": "EngineeringCRS", "name": "ETRS89 / UTM zone 31N",
        "datum": { "name": "Unknown engineering datum" } }

Every tile request for that store therefore fails, and ``rio-tiler`` turns it into a
blank map because the viewer has no ``tileerror`` handler.

The array data is already correct ETRS89 / UTM 31N - only the declaration is wrong. So
the fix is a metadata splice: copy a known-good ``PROJCS`` WKT (the ``orto`` store
carries one) into ``spatial_ref`` and drop the misleading ``epsg_code`` inference.

Metadata only. No array is read or rewritten, so this is seconds per store and cannot
damage pixel values.
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# EPSG:25831 - ETRS89 / UTM zone 31N. Written from the PROJ database rather than
# pasted, so it is reproducible and reviewable.
KNOWN_GOOD_WKT: dict[str, str] = {
    "EPSG:25831": (
        'PROJCS["ETRS89 / UTM zone 31N",'
        'GEOGCS["ETRS89",'
        'DATUM["European_Terrestrial_Reference_System_1989",'
        'SPHEROID["GRS 1980",6378137,298.257222101,AUTHORITY["EPSG","7019"]],'
        'AUTHORITY["EPSG","6258"]],'
        'PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
        'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],'
        'AUTHORITY["EPSG","4258"]],'
        'PROJECTION["Transverse_Mercator"],'
        'PARAMETER["latitude_of_origin",0],'
        'PARAMETER["central_meridian",3],'
        'PARAMETER["scale_factor",0.9996],'
        'PARAMETER["false_easting",500000],'
        'PARAMETER["false_northing",0],'
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
        'AXIS["Easting",EAST],AXIS["Northing",NORTH],'
        'AUTHORITY["EPSG","25831"]]'
    ),
}

ENGINEERING_ROOTS = ("LOCAL_CS", "ENGCRS", "ENGINEERINGCRS")


@dataclass
class CrsRepair:
    store: str
    before: str
    after: str
    changed: bool
    reason: str = ""


def declared_crs_wkt(store: Path | str) -> str | None:
    """The WKT currently declared by the base group's ``spatial_ref``."""
    import xarray as xr

    try:
        with xr.open_zarr(store, consolidated=False, chunks=None) as ds:
            if "spatial_ref" not in ds:
                return None
            attrs = ds["spatial_ref"].attrs
            wkt = attrs.get("crs_wkt") or attrs.get("spatial_ref")
            return str(wkt) if wkt else None
    except Exception:
        logger.debug("could not read spatial_ref for %s", store, exc_info=True)
        return None


def is_engineering_crs(wkt: str | None) -> bool:
    """True when the WKT root is an engineering CRS, which cannot be reprojected."""
    if not wkt:
        return False
    head = wkt.strip().upper()
    return any(head.startswith(root) for root in ENGINEERING_ROOTS)


def repair_crs(
    store: Path | str,
    *,
    target: str = "EPSG:25831",
    wkt: str | None = None,
    apply: bool = True,
) -> CrsRepair:
    """Replace an engineering CRS declaration with a real projected CRS.

    ``apply=False`` is a dry run: it reports what would change without writing.
    """
    import zarr

    path = Path(store)
    if not path.is_dir():
        msg = f"store not found: {path}"
        raise FileNotFoundError(msg)

    before = declared_crs_wkt(path) or ""
    if not is_engineering_crs(before):
        return CrsRepair(
            store=path.name,
            before=before,
            after=before,
            changed=False,
            reason="not an engineering CRS; left alone",
        )

    new_wkt = wkt or KNOWN_GOOD_WKT.get(target)
    if not new_wkt:
        msg = f"no known-good WKT for {target}"
        raise KeyError(msg)

    if not apply:
        return CrsRepair(
            store=path.name,
            before=before,
            after=new_wkt,
            changed=True,
            reason="dry run",
        )

    group = zarr.open_group(str(path), mode="r+")
    if "spatial_ref" not in group:
        msg = f"{path.name} has no spatial_ref group"
        raise KeyError(msg)
    ref = group["spatial_ref"]
    ref.attrs["crs_wkt"] = new_wkt
    ref.attrs["spatial_ref"] = new_wkt
    ref.attrs["epsg_code"] = int(target.split(":")[1]) if ":" in target else None
    # The old grid_mapping_name came from the engineering CRS; transverse_mercator is
    # what the PROJCS actually is.
    ref.attrs["grid_mapping_name"] = "transverse_mercator"

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        zarr.consolidate_metadata(str(path))

    logger.info("%s: CRS repaired LOCAL_CS -> %s", path.name, target)
    return CrsRepair(
        store=path.name, before=before, after=new_wkt, changed=True, reason=target
    )


def verify_tile_transform(store: Path | str) -> tuple[bool, str]:
    """Confirm rasterio can transform the declared CRS to Web Mercator.

    This is the exact operation ``rio-tiler`` performs to decide whether a tile is
    inside the dataset, so it reproduces the failure that blanks the map.
    """
    import xarray as xr
    from rasterio.warp import transform_bounds

    try:
        with xr.open_zarr(store, consolidated=False, chunks=None) as ds:
            if "spatial_ref" not in ds:
                return False, "no spatial_ref"
            attrs = ds["spatial_ref"].attrs
            wkt = attrs.get("crs_wkt") or attrs.get("spatial_ref")
            gt = str(attrs.get("GeoTransform", "")).split()
            height = int(ds.sizes.get("y", 0))
            width = int(ds.sizes.get("x", 0))
        if not wkt or len(gt) < 6:
            return False, "missing WKT or GeoTransform"
        x0, dx, _, y0, _, dy = (float(v) for v in gt[:6])
        transform_bounds(
            str(wkt),
            "EPSG:3857",
            left=min(x0, x0 + dx * width),
            bottom=min(y0, y0 + dy * height),
            right=max(x0, x0 + dx * width),
            top=max(y0, y0 + dy * height),
            densify_pts=21,
        )
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:160]}"


def summary(repair: CrsRepair) -> dict[str, Any]:
    head = repair.before.split("[", 1)[0] if repair.before else "none"
    return {
        "store": repair.store,
        "before": head,
        "changed": repair.changed,
        "reason": repair.reason,
    }
