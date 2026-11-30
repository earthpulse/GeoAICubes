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


@app.callback()
def _cli_entry() -> None:
    configure_logging()


@app.command("ok")
def ok_command() -> None:
    """Smoke check: package imports and reports version."""
    typer.echo(f"geoaicubes {__version__}: ok")


def _inventory_list_payload() -> dict:
    from geoaicubes.io.inventory import list_zarr_inventory

    return list_zarr_inventory().model_dump(mode="json")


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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
