"""Run environment: recorded once per run, never contains credentials."""

from __future__ import annotations

import json
import os
import platform
import socket
import statistics
import subprocess
import time
from dataclasses import asdict, dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from geoaicubes.config import project_root

_TRACKED_PACKAGES = (
    "xarray",
    "zarr",
    "dask",
    "numpy",
    "numcodecs",
    "fsspec",
    "s3fs",
    "rasterio",
    "rio-tiler",
    "titiler-core",
    "pandas",
)

BackendKind = Literal["local", "s3"]


@dataclass(frozen=True)
class BackendEnv:
    """Where the bytes live. Endpoint host, region and bucket name only."""

    kind: BackendKind
    label: str
    device: str | None = None
    endpoint: str | None = None
    region: str | None = None
    bucket: str | None = None


def _pkg_versions() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in _TRACKED_PACKAGES:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = "absent"
    return out


def _git() -> tuple[str, bool]:
    root = project_root()

    def run(*args: str) -> str:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return proc.stdout.strip()

    return run("rev-parse", "--short", "HEAD") or "unknown", bool(
        run("status", "--porcelain")
    )


def _host_only(endpoint: str) -> str:
    return endpoint.split("//")[-1].split("/")[0]


def measure_rtt(host: str, port: int = 443, attempts: int = 5) -> float | None:
    """Median TCP connect RTT in ms; None when unreachable.

    Used only for ``latency_floor_ms``, which is arithmetic, not a measurement.
    """
    from geoaicubes.perf.instrument import tcp_connect_ms

    samples = [
        ms
        for ms in (tcp_connect_ms(host, port) for _ in range(attempts))
        if ms is not None
    ]
    return round(statistics.median(samples), 2) if samples else None


def _device_for(path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["findmnt", "-n", "-o", "SOURCE", "-T", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    source = proc.stdout.strip()
    if not source:
        return None
    return source.split("[/")[0].rsplit("/", 1)[-1] or None


@dataclass(frozen=True)
class RunEnv:
    git_commit: str
    git_dirty: bool
    python: str = field(default_factory=platform.python_version)
    platform: str = field(default_factory=platform.platform)
    cpu_count: int = field(default_factory=lambda: os.cpu_count() or 1)
    packages: dict[str, str] = field(default_factory=_pkg_versions)
    backend: BackendEnv = field(default_factory=lambda: BackendEnv("local", "local"))
    thread_budget: int = 1
    rtt_ms: float | None = None
    hostname: str = field(default_factory=socket.gethostname)

    @classmethod
    def capture(
        cls,
        backend: BackendEnv,
        *,
        thread_budget: int = 1,
        root: Path | None = None,
    ) -> RunEnv:
        commit, dirty = _git()
        rtt = (
            measure_rtt(_host_only(backend.endpoint))
            if backend.kind == "s3" and backend.endpoint
            else None
        )
        device = (
            _device_for(root or project_root()) if backend.kind == "local" else None
        )
        return cls(
            git_commit=commit,
            git_dirty=dirty,
            backend=_with_device(backend, device),
            thread_budget=thread_budget,
            rtt_ms=rtt,
        )

    def record(self) -> dict[str, Any]:
        data = asdict(self)
        data["rtt_source"] = "tcp_connect_median" if self.rtt_ms else "unmeasured"
        data["utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return json.loads(json.dumps(data, default=str))


def _with_device(backend: BackendEnv, device: str | None) -> BackendEnv:
    return BackendEnv(
        kind=backend.kind,
        label=backend.label,
        device=device or backend.device,
        endpoint=backend.endpoint,
        region=backend.region,
        bucket=backend.bucket,
    )


def local_backend(root: Path | str = "data/updated") -> BackendEnv:
    return BackendEnv(
        kind="local", label="local", device=_device_for(Path(root).resolve())
    )


def s3_backend(label: str = "s3") -> BackendEnv:
    """Build from ``GEOAICUBES_S3__*`` (never from notebooks/.env)."""
    from geoaicubes.config import get_s3_settings

    cfg = get_s3_settings()
    return BackendEnv(
        kind="s3",
        label=label,
        endpoint=_host_only(cfg.endpoint_url),
        region=cfg.region,
        bucket=cfg.bucket,
    )
