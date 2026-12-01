"""Inventory caching and worker configuration.

Both exist for the same measured reason - the viewer's first paint - and both have a
failure mode that is invisible without a test:

* An inventory cache that never invalidates would keep serving a store set that no
  longer exists. "Pick up new data" is a requirement, so the invalidating cases are
  asserted explicitly, not just the hit path.
* Uvicorn **silently ignores** ``--workers`` when ``--reload`` is on. A test that only
  checked "workers is read from env" would pass while the setting did nothing, which is
  exactly the trap the entrypoint refuses.
"""

from __future__ import annotations

import os
import shutil

import pytest
import xarray as xr

from geoaicubes.io.inventory_cache import InventoryCache


@pytest.fixture
def zarr_root(tmp_path):
    """Two tiny stores, so store discovery has something to enumerate."""

    def make(name: str, size: int = 8) -> None:
        values = xr.DataArray(range(size * size)).values.reshape(size, size)
        ds = xr.Dataset(
            {"data": (("y", "x"), values.astype("uint8"))},
            coords={
                "y": [float(i) for i in range(size)],
                "x": [float(i) for i in range(size)],
            },
        )
        ds.to_zarr(tmp_path / name, mode="w", zarr_format=3, consolidated=True)

    make("a.zarr")
    make("b.zarr")
    return tmp_path


class _FakeStore:
    def __init__(self, store_id: str) -> None:
        self.id = store_id


class _FakeInventory:
    def __init__(self, ids: list[str]) -> None:
        self.stores = [_FakeStore(i) for i in ids]
        self.count = len(ids)


def _access(root):
    from geoaicubes.config import StoreAccess

    return StoreAccess.filesystem(root)


def test_repeated_calls_are_served_from_cache(zarr_root, monkeypatch) -> None:
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    cache = InventoryCache()
    access = _access(zarr_root)
    ids = ["a.zarr", "b.zarr"]
    builds = {"n": 0}

    def build(given: list[str]) -> _FakeInventory:
        builds["n"] += 1
        return _FakeInventory(given)

    first, hit1 = cache.get_or_build(access, store_ids=ids, build=build)
    second, hit2 = cache.get_or_build(access, store_ids=ids, build=build)

    assert builds["n"] == 1
    assert (hit1, hit2) == (False, True)
    assert second is first


def test_touched_metadata_invalidates(zarr_root, monkeypatch) -> None:
    """An ``optimise`` run rewrites zarr.json; the cache must notice."""
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "0")  # validate every call
    cache = InventoryCache()
    access = _access(zarr_root)
    ids = ["a.zarr"]
    builds = {"n": 0}

    def build(given: list[str]) -> _FakeInventory:
        builds["n"] += 1
        return _FakeInventory(given)

    cache.get_or_build(access, store_ids=ids, build=build)
    cache.get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 1, "unchanged store must not rebuild"

    meta = zarr_root / "a.zarr" / "zarr.json"
    meta.write_bytes(meta.read_bytes() + b" ")  # same mtime risk, different size
    os.utime(meta, (1, 1))

    cache.get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 2, "changed metadata must rebuild"


def test_added_store_invalidates(zarr_root, monkeypatch) -> None:
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    cache = InventoryCache()
    access = _access(zarr_root)
    builds = {"n": 0}

    def build(given: list[str]) -> _FakeInventory:
        builds["n"] += 1
        return _FakeInventory(given)

    cache.get_or_build(access, store_ids=["a.zarr"], build=build)
    inventory, from_cache = cache.get_or_build(
        access, store_ids=["a.zarr", "b.zarr"], build=build
    )
    assert builds["n"] == 2, "a new store must trigger a rebuild"
    assert from_cache is False
    assert inventory.count == 2


def test_removed_store_invalidates(zarr_root, monkeypatch) -> None:
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    cache = InventoryCache()
    access = _access(zarr_root)
    builds = {"n": 0}

    def build(given: list[str]) -> _FakeInventory:
        builds["n"] += 1
        return _FakeInventory(given)

    cache.get_or_build(access, store_ids=["a.zarr", "b.zarr"], build=build)
    cache.get_or_build(access, store_ids=["a.zarr"], build=build)
    assert builds["n"] == 2


def test_get_store_serves_warm_entry_without_rebuilding(zarr_root, monkeypatch) -> None:
    """The detail endpoint used to reopen the store; it must not need to."""
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    cache = InventoryCache()
    access = _access(zarr_root)

    cache.get_or_build(
        access, store_ids=["a.zarr"], build=lambda ids: _FakeInventory(ids)
    )
    assert cache.get_store(access, "a.zarr") is not None
    assert cache.get_store(access, "missing.zarr") is None


def test_different_roots_do_not_share_entries(zarr_root, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    other = tmp_path / "other"
    other.mkdir()
    shutil.copytree(zarr_root / "a.zarr", other / "c.zarr")
    cache = InventoryCache()

    cache.get_or_build(
        _access(zarr_root), store_ids=["a.zarr"], build=lambda i: _FakeInventory(i)
    )
    # A store from another root must not be visible through the first root's entry.
    assert cache.get_store(_access(other), "a.zarr") is None


def test_stats_report_rebuild_and_hit_counts(zarr_root, monkeypatch) -> None:
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    cache = InventoryCache()
    access = _access(zarr_root)
    build = lambda ids: _FakeInventory(ids)  # noqa: E731

    cache.get_or_build(access, store_ids=["a.zarr"], build=build)
    cache.get_or_build(access, store_ids=["a.zarr"], build=build)

    entry = cache.stats()["entries"][0]
    assert entry["rebuilds"] == 1
    assert entry["hits"] == 1


# --- shared snapshot across workers ------------------------------------------------
#
# Each uvicorn worker has its own memory, so without a shared snapshot the first N
# requests rebuild the inventory N times (measured: 254, 8, 7, 7, 253, 243, 9, 7 ms
# against 4 workers). The snapshot must save that work *without* weakening validation.


def _real_inventory(ids: list[str]):
    from geoaicubes.api.schemas.inventory import (
        ZarrInventoryList,
        ZarrStoreInventory,
    )

    stores = [
        ZarrStoreInventory(
            id=sid,
            uri=f"s3://b/p/{sid}",
            path=f"/local/{sid}",
            status="ok",
            error=None,
            dims=[],
            variables=[],
            crs=None,
            extent=None,
            time=None,
            nodata={},
            chunks={},
            tile_url_template={},
            render_capabilities={},
        )
        for sid in ids
    ]
    return ZarrInventoryList(stores=stores, count=len(stores))


@pytest.fixture
def snapshot_dir(tmp_path, monkeypatch):
    target = tmp_path / "snapshot"
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__DIR", str(target))
    monkeypatch.setenv("GEOAICUBES_INVENTORY_CACHE__TTL_S", "60")
    return target


def test_second_process_reuses_the_first_ones_snapshot(
    zarr_root, snapshot_dir
) -> None:
    """Simulates a second uvicorn worker: fresh memory, same shared directory."""
    access = _access(zarr_root)
    ids = ["a.zarr"]
    builds = {"n": 0}

    def build(given: list[str]):
        builds["n"] += 1
        return _real_inventory(given)

    first = InventoryCache()
    first.get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 1

    # A brand-new cache object has no memory of the build, like another worker.
    second = InventoryCache()
    inventory, from_cache = second.get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 1, "second worker should read the snapshot, not rebuild"
    assert from_cache is True
    assert inventory.count == 1


def test_snapshot_is_rejected_after_the_stores_change(zarr_root, snapshot_dir) -> None:
    """The snapshot must never outlive a data change."""
    access = _access(zarr_root)
    ids = ["a.zarr"]
    builds = {"n": 0}

    def build(given: list[str]):
        builds["n"] += 1
        return _real_inventory(given)

    InventoryCache().get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 1

    meta = zarr_root / "a.zarr" / "zarr.json"
    meta.write_bytes(meta.read_bytes() + b" ")
    os.utime(meta, (1, 1))

    second = InventoryCache()
    second.get_or_build(access, store_ids=ids, build=build)
    assert builds["n"] == 2, "a changed token must force a rebuild, not a snapshot read"


def test_snapshot_for_a_different_scope_is_ignored(
    zarr_root, tmp_path, snapshot_dir
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    shutil.copytree(zarr_root / "a.zarr", other / "a.zarr")
    build = _real_inventory

    InventoryCache().get_or_build(
        _access(zarr_root), store_ids=["a.zarr"], build=build
    )
    builds = {"n": 0}

    def counting(ids: list[str]):
        builds["n"] += 1
        return _real_inventory(ids)

    # Different root => different scope => must not reuse the snapshot.
    InventoryCache().get_or_build(_access(other), store_ids=["a.zarr"], build=counting)
    assert builds["n"] == 1


# --- workers ----------------------------------------------------------------------


def test_workers_default_to_one_without_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code default is conservative: 1 process unless the deployment says otherwise.

    The shipped configuration (`config/.env.example`, Compose) sets 8, which is where
    the measured curve flattens. Keeping 1 here means an unconfigured import of
    `geoaicubes.api.main` - a test, a one-off script - never forks 8 processes.
    """
    monkeypatch.delenv("GEOAICUBES_API_WORKERS", raising=False)
    from geoaicubes.api.main import workers_from_env

    assert workers_from_env() == 1


def test_shipped_config_sets_eight() -> None:
    """The deployment config, not the code, chooses the worker count."""
    import yaml

    from geoaicubes.config import project_root

    root = project_root()
    env_text = (root / "config" / ".env.example").read_text()
    assert "GEOAICUBES_API_WORKERS=8" in env_text

    compose = yaml.safe_load((root / "deploy" / "docker-compose.yml").read_text())
    workers = compose["services"]["api"]["environment"]["GEOAICUBES_API_WORKERS"]
    assert workers.endswith(":-8}"), workers


def test_workers_clamp_and_reject_garbage(monkeypatch: pytest.MonkeyPatch) -> None:
    from geoaicubes.api.main import DEFAULT_WORKERS, MAX_WORKERS, workers_from_env

    monkeypatch.setenv("GEOAICUBES_API_WORKERS", "0")
    assert workers_from_env() == DEFAULT_WORKERS
    monkeypatch.setenv("GEOAICUBES_API_WORKERS", "nonsense")
    assert workers_from_env() == DEFAULT_WORKERS
    monkeypatch.setenv("GEOAICUBES_API_WORKERS", str(MAX_WORKERS + 50))
    assert workers_from_env() == MAX_WORKERS


def test_reload_with_workers_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uvicorn ignores ``workers`` under ``reload``.

    Left to uvicorn this is a warning and a silent regression to one process, so the
    entrypoint raises instead. Without this test the guard could be removed and every
    other worker assertion would still pass.
    """
    monkeypatch.setenv("GEOAICUBES_API_RELOAD", "true")
    monkeypatch.setenv("GEOAICUBES_API_WORKERS", "4")
    from geoaicubes.api import main as api_main

    with pytest.raises(SystemExit, match="cannot be combined"):
        api_main.main()


def test_compose_api_runs_through_the_module() -> None:
    """Workers are only honoured via `python -m geoaicubes.api.main`.

    A uvicorn CLI command in compose would bypass the reload/workers validation above.
    """
    import yaml

    from geoaicubes.config import project_root

    path = project_root() / "deploy" / "docker-compose.yml"
    compose = yaml.safe_load(path.read_text())
    command = compose["services"]["api"]["command"]
    assert "geoaicubes.api.main" in command, f"unexpected api command: {command}"
    assert command[0] == "python"


def test_compose_does_not_disable_the_settings_it_declares() -> None:
    """The reload flag must default to false, or workers is silently ignored."""
    import yaml

    from geoaicubes.config import project_root

    path = project_root() / "deploy" / "docker-compose.yml"
    compose = yaml.safe_load(path.read_text())
    env = compose["services"]["api"]["environment"]
    assert "GEOAICUBES_API_WORKERS" in env
    reload = env["GEOAICUBES_API_RELOAD"]
    assert reload.endswith(":-false}"), reload
