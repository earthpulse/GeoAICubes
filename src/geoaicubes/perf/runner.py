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
from geoaicubes.perf.scenarios.ai import (
    build_chip_list,
    build_pixel_samples,
    run_a1,
    run_a2,
    split_spatial,
)
from geoaicubes.perf.scenarios.io import run_i0, run_i1, run_i2, run_i3
from geoaicubes.perf.scenarios.viewer import run_v1, run_v5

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
    "quick": ("I0", "I1", "I3", "V1"),
    "full": ("I0", "I1", "I2", "I3", "V1", "V5", "A1", "A2"),
}

# Named workloads. Each is one question about the demo stack, measured the
# same way against local disk and the object store.
WORKLOADS: dict[str, dict[str, Any]] = {
    "io": {"scenarios": ("I0", "I1", "I2", "I3"), "stores": None},
    "viz": {"scenarios": ("V1", "V5"), "stores": ("orto", "s2", "cobertes")},
    # Low zooms have no overview levels, so a single tile reprojects the whole
    # extent. Minutes, not seconds -- kept separate so `viz` stays fast.
    "overviews": {"scenarios": ("V1",), "stores": ("orto",)},
    "ai": {"scenarios": ("A1", "A2"), "stores": ("s2",)},
    "ndvi": {"scenarios": ("I3",), "stores": ("s2",)},
}

# Workload-level sample sizes. Small on purpose: the shape of the answer is
# what matters, and a large sweep multiplies cloud request cost.
RF_SAMPLES = 300
RF_VALIDATION_FRACTION = 0.25
CHIP_COUNT = 24
CHIP_CONCURRENCY: tuple[int, ...] = (1, 4)
SCREEN_CONCURRENCY: tuple[int, ...] = (1, 4)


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
    workload: str = ""
    # Label for the storage hypothesis under test. "baseline" is the
    # unmodified stores; a candidate layout or reader change gets its own name
    # so runs never overwrite each other.
    hypothesis: str = "baseline"

    def resolved_run_id(self) -> str:
        return self.run_id or time.strftime("baseline-%Y%m%dT%H%M%S", time.gmtime())

    @classmethod
    def for_workload(cls, workload: str, **overrides: Any) -> BaselineConfig:
        """Preset for one named workload (io, viz, ai, ndvi)."""
        if workload not in WORKLOADS:
            raise ValueError(
                f"Unknown workload {workload!r}; expected one of {sorted(WORKLOADS)}"
            )
        spec = WORKLOADS[workload]
        base: dict[str, Any] = {
            "workload": workload,
            "scenarios": spec["scenarios"],
            "manifest_mode": "full"
            if workload in ("viz", "ai", "overviews")
            else "quick",
            "repeats": 3,
            "preset": workload,
        }
        if spec["stores"]:
            base["stores"] = spec["stores"]
        base.update(overrides)
        return cls(**base)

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


CLOUD_LABEL = "cloud"


def run_dir_name(
    workload: str, backend: BackendEnv, hypothesis: str = "baseline"
) -> str:
    """``<hypothesis>-<workload>-<local|cloud>``.

    The backend is collapsed to ``local`` / ``cloud`` rather than the full
    ``s3`` label, so a run directory name reads the same whatever endpoint or
    bucket a hypothesis was tested against. The endpoint itself is recorded in
    ``env.json`` next to the run.
    """
    where = CLOUD_LABEL if backend.kind == "s3" else "local"
    return f"{hypothesis}-{workload}-{where}"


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
    """Run the selected scenarios and persist the rows, manifest and environment.

    Backend settings select the actual stores. The hypothesis labels a run.
    An explicit manifest overrides selection generation. Use a fresh out_dir
    for each run because existing files with the same names are replaced.
    """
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
        hypothesis=config.hypothesis,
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
            if "V1" in config.scenarios:
                from geoaicubes.perf.scenarios.viewer import OVERVIEW_ZOOMS, ZOOMS

                zooms = OVERVIEW_ZOOMS if config.workload == "overviews" else ZOOMS
                run_v1(
                    path,
                    profile,
                    run_id=run_id,
                    manifest_sha=sha,
                    backend=backend_label,
                    cache=config.cache,
                    repeats=config.repeats,
                    zooms=zooms,
                    on_row=sink,
                )
            if "V5" in config.scenarios:
                run_v5(
                    path,
                    profile,
                    run_id=run_id,
                    manifest_sha=sha,
                    backend=backend_label,
                    cache=config.cache,
                    repeats=config.repeats,
                    concurrency=SCREEN_CONCURRENCY,
                    on_row=sink,
                )
            if "A1" in config.scenarios and profile.band_dim is not None:
                window = next(
                    (w for w in manifest.windows if w.grid == profile.grid),
                    None,
                )
                if window is not None:
                    samples = build_pixel_samples(
                        y0=window.y0,
                        x0=window.x0,
                        height=window.size,
                        width=window.size,
                        positions=manifest.series_positions,
                        count=RF_SAMPLES,
                    )
                    train, _valid = split_spatial(samples)
                    run_a1(
                        path,
                        profile,
                        reader,
                        run_id=run_id,
                        manifest_sha=sha,
                        backend=backend_label,
                        cache=config.cache,
                        samples=train,
                        on_row=sink,
                    )
            if "A2" in config.scenarios and profile.band_dim is not None:
                window = next(
                    (w for w in manifest.windows if w.grid == profile.grid),
                    None,
                )
                if window is not None:
                    chips = build_chip_list(
                        y0=window.y0,
                        x0=window.x0,
                        height=window.size,
                        width=window.size,
                        positions=manifest.series_positions,
                        count=CHIP_COUNT,
                    )
                    run_a2(
                        path,
                        profile,
                        reader,
                        run_id=run_id,
                        manifest_sha=sha,
                        backend=backend_label,
                        cache=config.cache,
                        chips=chips,
                        concurrency=CHIP_CONCURRENCY,
                        on_row=sink,
                    )

    elapsed = time.perf_counter() - started
    if out_dir is not None:
        target = Path(out_dir)
    elif config.workload:
        target = Path(RUNS_SUBDIR) / run_dir_name(
            config.workload, backend, config.hypothesis
        )
    else:
        target = Path(RUNS_SUBDIR) / run_id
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
