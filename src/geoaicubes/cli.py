"""GeoAICubes CLI — smoke check only until feature commands land."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import typer

from geoaicubes import __version__
from geoaicubes.logging_config import configure_logging

DEFAULT_INVENTORY_EXPORT = Path("config/inventory-export.json")
DEFAULT_REPORT = Path("notebooks/REPORT_PERF.md")

app = typer.Typer(
    name="geoaicubes",
    help="EarthPulse GeoAICubes — ICGC datacloud demo stack.",
    no_args_is_help=True,
)

perf_app = typer.Typer(
    help="D1.3 performance benchmarks (I0-I3 baseline).", no_args_is_help=True
)
app.add_typer(perf_app, name="perf")

optimise_app = typer.Typer(
    help="Build optimised Zarr stores (overview levels) under data/optimised.",
    no_args_is_help=True,
)
app.add_typer(optimise_app, name="optimise")

stac_app = typer.Typer(
    help="Build a static STAC 1.1 catalog from Zarr stores (D3.1).",
    no_args_is_help=True,
)
app.add_typer(stac_app, name="stac")


@app.callback()
def _cli_entry() -> None:
    configure_logging()


@app.command("ok")
def ok_command() -> None:
    """Smoke check: package imports and reports version."""
    typer.echo(f"geoaicubes {__version__}: ok")


def _inventory_list_payload() -> dict:
    """Fresh inventory for a file snapshot.

    ``use_cache=False``: `inventory-export` and `inventory` exist to record the state of
    the stores at this moment, so returning a cached response would quietly produce a
    stale snapshot. The API endpoint is where caching belongs.
    """
    from geoaicubes.io.inventory import list_zarr_inventory

    return list_zarr_inventory(use_cache=False).model_dump(mode="json")


def _inventory_from_api(api_base: str) -> dict:
    url = f"{api_base.rstrip('/')}/api/v1/inventory/zarr"
    try:
        with urlopen(url, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        typer.secho(f"GET {url} failed ({exc.code}): {exc.reason}", err=True)
        raise typer.Exit(code=1) from exc
    except URLError as exc:
        typer.secho(f"GET {url} failed: {exc.reason}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("inventory-list")
def inventory_list_command() -> None:
    """List and introspect Zarr stores under the configured data root."""
    typer.echo(json.dumps(_inventory_list_payload(), indent=2))


@app.command("inventory-export")
def inventory_export_command(
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help="Path for the JSON snapshot (repo-relative by default).",
        ),
    ] = DEFAULT_INVENTORY_EXPORT,
    api_base: Annotated[
        str | None,
        typer.Option(
            "--api-base",
            envvar="GEOAICUBES_API_BASE_URL",
            help="Fetch live inventory from a running API (else use in-process I/O).",
        ),
    ] = None,
) -> None:
    """Write ``GET /api/v1/inventory/zarr`` payload to disk for filing."""
    payload = _inventory_from_api(api_base) if api_base else _inventory_list_payload()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    store_count = payload.get("count", len(payload.get("stores", [])))
    typer.echo(f"Wrote {output} ({store_count} stores)")


def _parse_csv(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@perf_app.command("env")
def perf_env(
    backend: Annotated[
        Literal["local", "s3"], typer.Option("--backend", help="Where the bytes live.")
    ] = "local",
    root: Annotated[Path, typer.Option("--root", help="Local Zarr root.")] = Path(
        "data/updated"
    ),
) -> None:
    """Print the run environment record as JSON (no credentials)."""
    from geoaicubes.perf.env import RunEnv, local_backend, s3_backend

    env = local_backend(root) if backend == "local" else s3_backend()
    typer.echo(
        json.dumps(RunEnv.capture(env, root=root).record(), indent=2, default=str)
    )


@perf_app.command("manifest")
def perf_manifest(
    out: Annotated[Path, typer.Option("--out", help="Manifest JSON path.")] = Path(
        "config/benchmarks/manifest-v1.json"
    ),
) -> None:
    """Write the frozen v1 selection set and print its hash."""
    from geoaicubes.perf.env import local_backend
    from geoaicubes.perf.manifest import build_default_manifest
    from geoaicubes.perf.runner import discover_s2_time

    manifest = build_default_manifest(discover_s2_time(None, local_backend()))
    written = manifest.write(out)
    typer.echo(
        f"Wrote {written} — {len(manifest.windows)} windows, "
        f"{len(manifest.fields)} fields, {len(manifest.series_positions)} valid dates, "
        f"sha={manifest.sha256()}"
    )


@perf_app.command("baseline")
def perf_baseline(
    backend: Annotated[
        Literal["local", "s3"], typer.Option("--backend", help="Where the bytes live.")
    ] = "local",
    preset: Annotated[
        Literal["quick", "full"],
        typer.Option(
            "--preset", help="quick = representative set; full = every window."
        ),
    ] = "quick",
    workload: Annotated[
        str | None,
        typer.Option(
            "--workload",
            help=(
                "Named workload: io (I*), viz (V*), ai (A1/A2), ndvi (I3). "
                "Implies scenarios and output directory."
            ),
        ),
    ] = None,
    hypothesis: Annotated[
        str,
        typer.Option(
            "--hypothesis",
            help=(
                "Label for the storage hypothesis under test. Output goes to "
                "runs/<hypothesis>-<workload>-<local|cloud>."
            ),
        ),
    ] = "baseline",
    out: Annotated[Path | None, typer.Option("--out", help="Output directory.")] = None,
    readers: Annotated[
        str | None, typer.Option("--readers", help="Comma-separated reader ids.")
    ] = None,
    stores: Annotated[
        str | None, typer.Option("--stores", help="Comma-separated store names.")
    ] = None,
    scenarios: Annotated[
        str | None,
        typer.Option(
            "--scenarios",
            help=(
                "Comma-separated ids: I0-I3 (I/O), V1,V5 (viewer), "
                "A1,A2 (AI data path)."
            ),
        ),
    ] = None,
    repeats: Annotated[
        int | None, typer.Option("--repeats", help="Repeats per case.")
    ] = None,
    cache: Annotated[str, typer.Option("--cache", help="warm or cold.")] = "warm",
    threads: Annotated[
        int, typer.Option("--threads", help="Declared thread budget.")
    ] = 1,
) -> None:
    """Run the baseline against the unmodified stores (numbers stream to the log)."""
    from geoaicubes.perf.env import local_backend, s3_backend
    from geoaicubes.perf.runner import BaselineConfig, run_baseline

    overrides: dict[str, object] = {"cache": cache, "hypothesis": hypothesis}
    if readers:
        overrides["readers"] = _parse_csv(readers)
    if stores:
        overrides["stores"] = _parse_csv(stores)
    if scenarios:
        overrides["scenarios"] = _parse_csv(scenarios)
    if repeats:
        overrides["repeats"] = repeats

    if workload:
        config = BaselineConfig.for_workload(workload, **overrides)  # type: ignore[arg-type]
    else:
        factory = BaselineConfig.full if preset == "full" else BaselineConfig.quick
        config = factory(**overrides)  # type: ignore[arg-type]
    backend_env = local_backend() if backend == "local" else s3_backend()
    result = run_baseline(config, backend_env, out_dir=out, thread_budget=threads)
    typer.echo(
        f"{result['rows']} rows in {result['seconds']}s -> {result['out_dir']} "
        f"(manifest {result['sha']})"
    )


@perf_app.command("workloads")
def perf_workloads() -> None:
    """List named workloads and the directory each run would write to."""
    from geoaicubes.perf.env import BackendEnv
    from geoaicubes.perf.runner import WORKLOADS, run_dir_name

    local = BackendEnv(kind="local", label="local")
    cloud = BackendEnv(kind="s3", label="s3")
    for name, spec in WORKLOADS.items():
        typer.echo(
            f"{name:6s} scenarios={'+'.join(spec['scenarios']):14s} "
            f"dirs={run_dir_name(name, local)} "
            f"| {run_dir_name(name, cloud)}"
        )


@perf_app.command("compare")
def perf_compare(
    local_run: Annotated[Path, typer.Argument(help="Baseline run directory (local).")],
    s3_run: Annotated[
        Path | None, typer.Argument(help="Baseline run directory (s3).")
    ] = None,
    report: Annotated[Path, typer.Option("--report", help="Markdown report path.")] = (
        DEFAULT_REPORT
    ),
) -> None:
    """Rebuild the markdown report from one or two baseline runs."""
    from geoaicubes.perf.report import build_document
    from geoaicubes.perf.rows import read_rows

    def _rtt(run: Path) -> float | None:
        env_path = run / "env.json"
        if not env_path.is_file():
            return None
        payload = json.loads(env_path.read_text(encoding="utf-8"))
        return payload.get("rtt_ms")

    local_rows = read_rows(local_run / "runs.csv")
    s3_rows = read_rows(s3_run / "runs.csv") if s3_run else None
    document = build_document(
        local_rows=local_rows,
        local_rtt=_rtt(local_run),
        s3_rows=s3_rows,
        s3_rtt=_rtt(s3_run) if s3_run else None,
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(document, encoding="utf-8")
    typer.echo(f"Wrote {report}")


# --- optimise ---------------------------------------------------------------


def _parse_levels(raw: str) -> tuple[int, ...]:
    return tuple(int(p) for p in raw.split(",") if p.strip())


@optimise_app.command("build")
def optimise_build(
    store: Annotated[
        list[str] | None,
        typer.Option("--store", "-s", help="Store name; repeatable. Omit with --all."),
    ] = None,
    all_stores: Annotated[
        bool, typer.Option("--all", help="Build every store in the source tree.")
    ] = False,
    source: Annotated[
        Path | None, typer.Option("--source", help="Source Zarr root (default: env).")
    ] = None,
    target: Annotated[
        Path | None,
        typer.Option("--target", help="Optimised root (default: data/optimised)."),
    ] = None,
    levels: Annotated[
        str, typer.Option("--levels", help="Decimation factors, e.g. 8,64.")
    ] = "8,64",
    overwrite: Annotated[
        bool, typer.Option("--overwrite", help="Rebuild levels that already exist.")
    ] = False,
    no_copy: Annotated[
        bool,
        typer.Option("--no-copy", help="Write levels in place instead of mirroring."),
    ] = False,
) -> None:
    """Build overview levels into data/optimised (source is never modified)."""
    from geoaicubes.io.optimise import optimise_all, optimise_store

    factors = _parse_levels(levels)
    if not all_stores and not store:
        typer.secho("Pass --store NAME (repeatable) or --all.", err=True)
        raise typer.Exit(code=2)

    if all_stores:
        results = optimise_all(
            source_root=source,
            target_root=target,
            levels=factors,
            copy=not no_copy,
            overwrite=overwrite,
        )
    else:
        results = [
            optimise_store(
                name,
                source_root=source,
                target_root=target,
                levels=factors,
                copy=not no_copy,
                overwrite=overwrite,
            )
            for name in store or []
        ]

    failed = 0
    for result in results:
        if not result.ok:
            failed += 1
            typer.secho(f"FAIL {result.store}: {result.error}", err=True)
            continue
        summary = ", ".join(
            f"{lv.name}={lv.shape} @{lv.resolution:g}m" for lv in result.levels
        )
        typer.echo(f"{result.store}: {summary or 'no levels'}")
    if failed:
        raise typer.Exit(code=1)


@optimise_app.command("verify")
def optimise_verify(
    target: Annotated[
        Path | None, typer.Option("--target", help="Optimised root (default: env).")
    ] = None,
    levels: Annotated[
        str, typer.Option("--levels", help="Decimation factors, e.g. 8,64.")
    ] = "8,64",
) -> None:
    """Assert every built level is georeferenced and non-degenerate."""
    from geoaicubes.io.optimise import verify_all

    problems = verify_all(target_root=target, levels=_parse_levels(levels))
    if not problems:
        typer.echo("All levels verified.")
        return
    for store, message in problems:
        typer.secho(f"{store}: {message}", err=True)
    raise typer.Exit(code=1)


@optimise_app.command("geozarr")
def optimise_geozarr(
    store: Annotated[
        list[str] | None,
        typer.Option("--store", "-s", help="Store name; repeatable. Omit with --all."),
    ] = None,
    all_stores: Annotated[
        bool, typer.Option("--all", help="Upgrade every store in the optimised root.")
    ] = False,
    target: Annotated[
        Path | None, typer.Option("--target", help="Optimised root (default: env).")
    ] = None,
) -> None:
    """Add OGC GeoZarr convention attributes to already-built stores.

    Metadata only: no array is read or rewritten, so this is seconds per store and
    cannot damage data. Additive - existing keys are left in place.
    """
    from geoaicubes.config import optimised_root_from_env
    from geoaicubes.io.geozarr import apply_geozarr, summarise
    from geoaicubes.io.optimise import list_stores

    root = target or optimised_root_from_env()
    if not all_stores and not store:
        typer.secho("Pass --store NAME (repeatable) or --all.", err=True)
        raise typer.Exit(code=2)

    names = (
        [p.name for p in list_stores(root)]
        if all_stores
        else [s if s.endswith(".zarr") else f"{s}.zarr" for s in store or []]
    )

    failed = 0
    for name in names:
        path = root / name
        try:
            apply_geozarr(path)
        except Exception as exc:
            failed += 1
            typer.secho(f"FAIL {name}: {type(exc).__name__}: {exc}", err=True)
            continue
        info = summarise(path)
        typer.echo(
            f"{name}: proj={info['proj_code']} levels={len(info['levels'])} "
            f"conventions={','.join(info['conventions'])}"
        )
    if failed:
        raise typer.Exit(code=1)


@optimise_app.command("stats")
def optimise_stats(
    store: Annotated[
        list[str] | None,
        typer.Option("--store", "-s", help="Store name; repeatable. Omit with --all."),
    ] = None,
    all_stores: Annotated[
        bool, typer.Option("--all", help="Compute stats for every store.")
    ] = False,
    target: Annotated[
        Path | None, typer.Option("--target", help="Optimised root (default: env).")
    ] = None,
    time_index: Annotated[
        int, typer.Option("--time-index", help="Acquisition to sample (-1 = all).")
    ] = 0,
) -> None:
    """Compute per-band statistics so tile stretches come from the data.

    Without this the tiler guesses a stretch from dtype alone: `nDSM` (float, -7..23 m)
    gets `(0, 3000)` and renders black, and `s2` (uint16 peaking near 10000) gets
    `(0, 65535)` and renders near-black.
    """
    from geoaicubes.config import optimised_root_from_env, source_root_from_env
    from geoaicubes.io.optimise import list_stores
    from geoaicubes.io.stats import compute_store_stats, write_stats

    if not all_stores and not store:
        typer.secho("Pass --store NAME (repeatable) or --all.", err=True)
        raise typer.Exit(code=2)

    failed = 0
    # Stats belong on the tree the tiler actually reads. Compute on the source so both
    # trees can be stamped from one measurement.
    for root in (source_root_from_env(), target or optimised_root_from_env()):
        if not root.is_dir():
            continue
        names = (
            [p.name for p in list_stores(root)]
            if all_stores
            else [s if s.endswith(".zarr") else f"{s}.zarr" for s in store or []]
        )
        for name in names:
            path = root / name
            if not path.is_dir():
                continue
            try:
                stats = compute_store_stats(
                    path, time_index=None if time_index < 0 else time_index
                )
                write_stats(path, stats)
            except Exception as exc:
                failed += 1
                typer.secho(f"FAIL {path}: {type(exc).__name__}: {exc}", err=True)
                continue
            for b in stats.bands:
                typer.echo(
                    f"{root.name}/{name[:28]:28s} band {b.index:2d} {b.label:5s} "
                    f"p2={b.p2:<10.4g} p98={b.p98:<10.4g}"
                )
    if failed:
        raise typer.Exit(code=1)


@optimise_app.command("list")
def optimise_list() -> None:
    """Show the source root, optimised root, and the stores found in each."""
    from geoaicubes.config import optimised_root_from_env, source_root_from_env
    from geoaicubes.io.optimise import list_stores

    src = source_root_from_env()
    dst = optimised_root_from_env()
    typer.echo(f"source:    {src}")
    typer.echo(f"optimised: {dst}")
    typer.echo(f"source stores:    {len(list_stores(src))}")
    typer.echo(f"optimised stores: {len(list_stores(dst))}")


def _iso_or_none(raw: str | None) -> str | None:
    if not raw:
        return None
    import pandas as pd

    ts = pd.Timestamp(raw)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert("UTC").isoformat().replace("+00:00", "Z")


def _prompt_datetime(store_id: str) -> str | None:
    """Ask for the one date a store cannot supply. ``None`` when the user skips."""
    typer.secho(
        f"\n{store_id}: the store has no time dimension, and STAC requires a datetime.",
        fg=typer.colors.YELLOW,
    )
    raw = typer.prompt(
        "  Datetime (e.g. 2023-01-01 or 2023-01-01T00:00:00Z), blank to skip",
        default="",
        show_default=False,
    )
    return _iso_or_none(raw.strip() or None)


def _stores_from_root(root: Path, only: list[str] | None) -> list:
    from geoaicubes.io.optimise import list_stores
    from geoaicubes.stac.describe import StoreSpec

    paths = list_stores(root)
    if only:
        wanted = {name.removesuffix(".zarr") for name in only}
        paths = [p for p in paths if p.name.removesuffix(".zarr") in wanted]
        missing = wanted - {p.name.removesuffix(".zarr") for p in paths}
        if missing:
            typer.secho(f"Unknown store(s): {', '.join(sorted(missing))}", err=True)
            raise typer.Exit(code=2)
    return [StoreSpec(id=p.name.removesuffix(".zarr"), path=p) for p in paths]


@stac_app.command("build")
def stac_build(
    root: Annotated[
        Path | None,
        typer.Option(
            "--root", help="Zarr root to describe (default: GEOAICUBES_LOCAL__ROOT)."
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Catalog output dir (default: GEOAICUBES_STAC__ROOT).",
        ),
    ] = None,
    store: Annotated[
        list[str] | None,
        typer.Option("--store", "-s", help="Only these stores; repeatable."),
    ] = None,
    base_url: Annotated[
        str | None,
        typer.Option("--base-url", help="Public URL of the catalog (default: env)."),
    ] = None,
    data_base_url: Annotated[
        str | None,
        typer.Option("--data-base-url", help="Public URL prefix of the Zarr stores."),
    ] = None,
    interactive: Annotated[
        bool,
        typer.Option(
            "--interactive/--no-interactive", help="Prompt for what cannot be inferred."
        ),
    ] = True,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict/--lenient", help="Fail, or skip, stores that cannot be described."
        ),
    ] = True,
) -> None:
    """Write ``catalog.json`` + ``collection.json`` + one Item per Zarr store.

    Everything readable from a store is read from it: CRS, grid, pyramid levels,
    dimensions, band labels, measured stretch, nodata. Only what a store cannot carry
    is asked for - the license, the datetime of a store with no time axis, and any
    class legend - and each of those can be given by flag instead.
    """
    from geoaicubes.config import (
        data_base_url_from_env,
        data_s3_uri_for_env,
        load_local_data_from_env,
        stac_base_url_from_env,
        stac_root_from_env,
    )
    from geoaicubes.stac import build_catalog_tree, summarise
    from geoaicubes.stac.describe import CatalogSpec

    zarr_root = root or load_local_data_from_env().local_zarr_root()
    if not zarr_root.is_dir():
        typer.secho(f"Zarr root missing: {zarr_root}", err=True)
        raise typer.Exit(code=2)

    # An explicit --base-url wins over the environment; otherwise stay relative, so the
    # committed catalog is valid on whatever host serves it.
    resolved_base = base_url or stac_base_url_from_env()
    catalog = CatalogSpec(
        id="geoaicubes",
        title="GeoAICubes",
        description="EarthPulse GeoAICubes demo cubes (ICGC).",
        base_url=resolved_base,
        data_base_url=data_base_url or data_base_url_from_env(),
        s3_uri_for=data_s3_uri_for_env,
    )
    if resolved_base:
        typer.echo(f"absolute links from {resolved_base}")
    else:
        typer.echo(
            "relative links: the catalog works on any host that serves it. "
            "Set --base-url / GEOAICUBES_STAC__BASE_URL to pin one."
        )

    specs = _stores_from_root(zarr_root, store)
    if not specs:
        typer.secho(f"No .zarr stores under {zarr_root}", err=True)
        raise typer.Exit(code=2)

    # Ask up front, for the stores that need it, so the build itself is not interactive.
    if interactive:
        resolved = []
        for spec in specs:
            try:
                import xarray as xr

                from geoaicubes.stac.describe import read_dimensions

                with xr.open_zarr(spec.path, consolidated=True, chunks=None) as ds:
                    dims = read_dimensions(ds, variable=spec.variable)
                has_time = any(d.get("type") == "temporal" for d in dims.values())
            except Exception:
                has_time = True  # let the build report the real error
            if not has_time:
                spec.datetime = _prompt_datetime(spec.id)
            resolved.append(spec)
        specs = resolved

    result = build_catalog_tree(
        catalog, specs, output or stac_root_from_env(), strict=strict
    )
    typer.echo(summarise(result))
    if result.skipped:
        typer.secho(
            f"{len(result.skipped)} store(s) skipped; re-run with --strict to see why.",
            fg=typer.colors.YELLOW,
            err=True,
        )


@stac_app.command("inspect")
def stac_inspect(
    store: Annotated[Path, typer.Argument(help="Path to a .zarr store.")],
    variable: Annotated[str, typer.Option("--variable", help="Array name.")] = "data",
) -> None:
    """Print what a store yields, without writing anything.

    The fastest way to see whether a new cube can be described automatically, and
    which parameters you will still have to supply.
    """
    import xarray as xr

    from geoaicubes.stac.describe import read_bands, read_dimensions, read_grid

    grid = read_grid(store)
    bands = read_bands(store, variable=variable)
    with xr.open_zarr(store, consolidated=True, chunks=None) as ds:
        dims = read_dimensions(ds, variable=variable)

    typer.echo(f"crs:       {grid.crs}")
    typer.echo(f"bbox:      {list(grid.bbox)}")
    typer.echo(f"shape:     {list(grid.shape)}  ({grid.resolution:g} m)")
    typer.echo(f"levels:    {[f for f, _ in grid.levels] or 'none'}")
    typer.echo(f"dimensions: {', '.join(dims) or 'none'}")
    for band in bands:
        stretch = band.rescale()
        label = band.label or variable
        extra = f" stretch={stretch}" if stretch else ""
        typer.echo(
            f"  band {band.index}: {label} {band.dtype}{extra} nodata={band.nodata}"
        )

    missing: list[str] = []
    if not any(d.get("type") == "temporal" for d in dims.values()):
        missing.append("datetime (no time axis)")
    if not any(b.label for b in bands):
        missing.append("band names (array has no band coordinate)")
    if missing:
        typer.secho("\nNeeds from you:", fg=typer.colors.YELLOW)
        for item in missing:
            typer.echo(f"  - {item}")
    else:
        typer.secho("\nFully describable without extra input.", fg=typer.colors.GREEN)


@stac_app.command("validate")
def stac_validate(
    root: Annotated[
        Path | None,
        typer.Argument(help="Catalog dir (default: GEOAICUBES_STAC__ROOT)."),
    ] = None,
) -> None:
    """Validate every document with ``stac-valid`` if it is installed."""
    import shutil
    import subprocess

    from geoaicubes.config import stac_root_from_env

    catalog_root = root or stac_root_from_env()
    documents = sorted(str(p) for p in catalog_root.rglob("*.json"))
    if not documents:
        typer.secho(f"No STAC documents under {catalog_root}", err=True)
        raise typer.Exit(code=2)

    tool = shutil.which("stac-valid")
    if not tool:
        typer.secho(
            "stac-valid not found. Install it with: uv tool run stac-valid ...",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=2)
    result = subprocess.run([tool, "batch", *documents], check=False)
    raise typer.Exit(code=result.returncode)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
