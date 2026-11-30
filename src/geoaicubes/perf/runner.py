"""Baseline orchestration: resolve stores, run scenarios, write artefacts."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import xarray as xr

from geoaicubes.config import get_store_access_from_env
from geoaicubes.demo.icgc_derived import UPDATED_STORES
from geoaicubes.perf.env import BackendEnv, RunEnv
from geoaicubes.perf.manifest import (
    ScenarioManifest,
    build_default_manifest,
    build_quick_manifest,
)
from geoaicubes.perf.progress import format_row, log_phase
from geoaicubes.perf.readers import (
    READERS,
    ReaderSpec,
    StoreTarget,
    build_store,
    is_remote,
)
from geoaicubes.perf.report import build_document
from geoaicubes.perf.rows import RunRow, write_rows
from geoaicubes.perf.scenarios import PROFILES
from geoaicubes.perf.scenarios.io import run_i0, run_i1, run_i2, run_i3

logger = logging.getLogger(__name__)

RUNS_SUBDIR = "runs"

# Presets keep the default run short. `quick` is a representative set that
# finishes in about a second locally and a minute or two against a remote
# endpoint; `full` walks every window kind and size.
PRESET_SIZES: dict[str, tuple[int, ...] | None] = {
    "quick": (256,),
    "full": None,
}
PRESET_SCENARIOS: dict[str, tuple[str, ...]] = {
    "quick": ("I0", "I1", "I3"),
    "full": ("I0", "I1", "I2", "I3"),
}


@dataclass
class BaselineConfig:
    stores: tuple[str, ...] = ("cobertes", "s2", "ndsm", "orto")
    readers: tuple[str, ...] = ("numpy", "dask-native")
    scenarios: tuple[str, ...] = ("I0", "I1", "I3")
    repeats: int = 3
    workers: tuple[int, ...] = (1, 4)
    cache: str = "warm"
    sizes: tuple[int, ...] | None = (256,)
    preset: str = "quick"
    run_id: str = ""
    manifest_mode: str = "quick"

    def resolved_run_id(self) -> str:
        return self.run_id or time.strftime("baseline-%Y%m%dT%H%M%S", time.gmtime())

    @classmethod
    def quick(cls, **overrides: Any) -> BaselineConfig:
        base: dict[str, Any] = {
            "sizes": PRESET_SIZES["quick"],
            "scenarios": PRESET_SCENARIOS["quick"],
            "manifest_mode": "quick",
            "repeats": 3,
            "preset": "quick",
        }
        base.update(overrides)
        return cls(**base)

    @classmethod
    def full(cls, **overrides: Any) -> BaselineConfig:
        base: dict[str, Any] = {
            "sizes": PRESET_SIZES["full"],
            "scenarios": PRESET_SCENARIOS["full"],
            "manifest_mode": "full",
            "repeats": 5,
            "preset": "full",
        }
        base.update(overrides)
        return cls(**base)


def _resolve_readers(names: tuple[str, ...]) -> list[ReaderSpec]:
    out: list[ReaderSpec] = []
    for name in names:
        if name not in READERS:
            valid = sorted(READERS)
            raise ValueError(f"Unknown reader {name!r}; expected one of {valid}")
        out.append(READERS[name])
    return out


def _resolve_stores(
    names: tuple[str, ...], backend: BackendEnv
) -> dict[str, StoreTarget]:
    """Resolve store ids to local paths or ``s3://`` URIs, per backend.

    Same stores, same names, same selections — only the storage changes. Keeping
    this a single function is what makes the local/cloud comparison valid.
    """
    access = get_store_access_from_env(backend.kind)
    resolved: dict[str, StoreTarget] = {}
    for name in names:
        profile = PROFILES[name]
        store_id = UPDATED_STORES[profile.store_key]
        target = access.store_open_target(store_id)
        if not is_remote(target) and not Path(target).is_dir():
            raise FileNotFoundError(f"Store not found for {name!r}: {target}")
        resolved[name] = target
    return resolved


def discover_s2_time(
    targets: dict[str, StoreTarget] | None, backend: BackendEnv
) -> Any:
    """Valid S2 dates, read from the store rather than assumed.

    Falls back to the local tree when the S2 store is not in scope, so a run
    restricted to other stores still gets a correct manifest.
    """
    sentinel = UPDATED_STORES["sentinel"]
    target = (targets or {}).get("s2")
    if target is None:
        try:
            target = get_store_access_from_env(backend.kind).store_open_target(sentinel)
        except Exception:
            return []
    if not is_remote(target) and not Path(target).is_dir():
        return []
    store = build_store(target, consolidated=True)
    ds = xr.open_zarr(store, consolidated=True, chunks=None)
    try:
        return ds.time.values
    finally:
        ds.close()


def build_manifest(
    mode: str, targets: dict[str, StoreTarget] | None, backend: BackendEnv
) -> ScenarioManifest:
    time_values = discover_s2_time(targets, backend)
    if mode == "full":
        return build_default_manifest(time_values)
    return build_quick_manifest(time_values)


def run_baseline(
    config: BaselineConfig,
    backend: BackendEnv,
    *,
    out_dir: Path | None = None,
    manifest: ScenarioManifest | None = None,
    root: Path | None = None,
    thread_budget: int = 1,
) -> dict[str, Any]:
    """Run the frozen scenarios; write runs.csv, summary.md and env.json."""
    started = time.perf_counter()
    run_id = config.resolved_run_id()
    stores = _resolve_stores(config.stores, backend)
    readers = _resolve_readers(tuple(config.readers))

    if manifest is None:
        manifest = build_manifest(config.manifest_mode, stores, backend)
    sha = manifest.sha256()

    env = RunEnv.capture(backend, thread_budget=thread_budget, root=root)
    backend_label = backend.kind

    log_phase(
        "baseline start",
        run=run_id,
        backend=backend_label,
        preset=config.preset,
        stores=len(stores),
        readers=len(readers),
        windows=len(manifest.windows),
        dates=len(manifest.series_positions),
        repeats=config.repeats,
        manifest=sha,
        rtt=f"{env.rtt_ms:.1f}ms" if env.rtt_ms else "-",
    )

    rows: list[RunRow] = []

    def sink(row: RunRow) -> None:
        rows.append(row)
        logger.info("  %s", format_row(row))

    total_units = len(stores) * len(readers)
    unit = 0
    for store_name, path in stores.items():
        profile = PROFILES[store_name]
        for reader in readers:
            unit += 1
            log_phase(
                f"[{unit}/{total_units}] store",
                store=store_name,
                reader=reader.id,
                grid=profile.grid,
            )
            common: dict[str, Any] = {
                "run_id": run_id,
                "manifest_sha": sha,
                "backend": backend_label,
                "cache": config.cache,
                "on_row": sink,
            }
            if "I0" in config.scenarios:
                run_i0(path, profile, reader, repeats=config.repeats, **common)
            if "I1" in config.scenarios:
                run_i1(
                    path,
                    profile,
                    reader,
                    manifest,
                    repeats=config.repeats,
                    sizes=config.sizes,
                    **common,
                )
            if "I2" in config.scenarios:
                run_i2(
                    path,
                    profile,
                    reader,
                    manifest,
                    worker_counts=config.workers,
                    **common,
                )
            if "I3" in config.scenarios and profile.band_dim is not None:
                run_i3(
                    path, profile, reader, manifest, repeats=config.repeats, **common
                )

    elapsed = time.perf_counter() - started
    target = Path(out_dir or Path(RUNS_SUBDIR) / run_id)
    target.mkdir(parents=True, exist_ok=True)
    write_rows(target / "runs.csv", rows)
    (target / "manifest.json").write_text(
        json.dumps(manifest.to_json(), indent=2) + "\n", encoding="utf-8"
    )
    (target / "env.json").write_text(
        json.dumps(env.record(), indent=2, default=str) + "\n", encoding="utf-8"
    )

    as_dicts = [row.__dict__ for row in rows]
    document = build_document(
        local_rows=as_dicts if backend.kind == "local" else [],
        local_rtt=env.rtt_ms if backend.kind == "local" else None,
        s3_rows=as_dicts if backend.kind == "s3" else None,
        s3_rtt=env.rtt_ms if backend.kind == "s3" else None,
        env_records=env.record(),
    )
    (target / "summary.md").write_text(document, encoding="utf-8")

    log_phase(
        "baseline done", rows=len(rows), seconds=f"{elapsed:.1f}", out=str(target)
    )
    return {
        "run_id": run_id,
        "out_dir": str(target),
        "rows": len(rows),
        "sha": sha,
        "seconds": round(elapsed, 2),
    }
