"""Zarr inventory HTTP routes (Step 1 I4)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from geoaicubes.api.schemas.inventory import ZarrInventoryList, ZarrStoreInventory
from geoaicubes.io.inventory import get_store_inventory, list_zarr_inventory

router = APIRouter(tags=["inventory"])


@router.get("/inventory/zarr", response_model=ZarrInventoryList)
def list_zarr_stores(
    refresh: bool = Query(
        default=False,
        description="Bypass the validated cache and re-read every store",
    ),
) -> ZarrInventoryList:
    """Enumerate every ``*.zarr`` under the configured storage root.

    Cached between requests and revalidated against store metadata, so a page reload
    costs nothing while a newly added or rebuilt store is still picked up.
    ``?refresh=true`` forces a full re-read (`make inventory-export` uses that).
    """
    return list_zarr_inventory(use_cache=not refresh)


@router.get("/inventory/zarr/{store_id}", response_model=ZarrStoreInventory)
def get_zarr_store(
    store_id: str,
    refresh: bool = Query(default=False, description="Bypass the cache"),
) -> ZarrStoreInventory:
    """Return inventory for one store id (basename including ``.zarr``).

    Served from the cached list when it is warm. The previous implementation reopened
    the store on every call with ``probe_reads=True``; the viewer issued one of these
    per store on startup purely to fill in fields the list already carries, which over
    S3 meant seconds of redundant work.
    """
    if not refresh:
        cached = _cached_store(store_id)
        if cached is not None:
            return cached

    store = get_store_inventory(store_id, probe_reads=True)
    if store is None:
        raise HTTPException(status_code=404, detail=f"Unknown Zarr store: {store_id}")
    return store


def _cached_store(store_id: str) -> ZarrStoreInventory | None:
    from geoaicubes.config import get_store_access_from_env
    from geoaicubes.io.inventory_cache import get_inventory_cache

    try:
        access = get_store_access_from_env()
    except Exception:
        return None
    found = get_inventory_cache().get_store(access, store_id)
    if found is None:
        return None
    return found
