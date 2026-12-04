#!/usr/bin/env python3
"""Build ICGC demo derived Zarr stores under ``data/updated/`` (run outside Jupyter)."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from tqdm import tqdm

from geoaicubes.config import StorageConfigError
from geoaicubes.demo.icgc_derived import (
    build_cobertes_merged,
    build_ndsm_merged,
    build_orto_merged,
    build_sentinel_renamed,
    default_output_root,
    resolve_source_root,
)

logger = logging.getLogger("build_data_updates")

StepFn = Callable[[Path, Path], Path]

BUILD_STEPS: tuple[tuple[str, str, StepFn], ...] = (
    ("cobertes", "Cobertes — merge 2023+2024 on time + legend attrs", build_cobertes_merged),
    ("sentinel", "Sentinel-2 — band dim labels B02…B12", build_sentinel_renamed),
    ("ndsm", "nDSM — merge 2024+2025 on time", build_ndsm_merged),
    ("orto", "Orto — merge 2024+2025 + band labels (~70 GiB)", build_orto_merged),
)


def _configure_logging(*, level: int, log_file: Path | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    out_default = default_output_root()
    parser = argparse.ArgumentParser(
        description="Build GeoAICubes demo Zarr stores under data/updated/."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help=(
            "ICGC per-year delivery root (else GEOAICUBES_SOURCE__ROOT in .env)"
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=out_default,
        help=f"Output root (default: {out_default})",
    )
    parser.add_argument(
        "--skip-orto",
        action="store_true",
        help="Skip the large orto merge",
    )
    parser.add_argument(
        "--allow-damaged-chunks",
        action="store_true",
        help=(
            "Orto merge: log bad Zarr shards, fill nodata (0), do not abort"
        ),
    )
    parser.add_argument(
        "--only",
        choices=[name for name, _, _ in BUILD_STEPS],
        action="append",
        help="Run only these steps (repeatable)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Optional log file path",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Debug logging (-vv)",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Warnings and errors only",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.quiet:
        level = logging.WARNING
    elif args.verbose >= 2:
        level = logging.DEBUG
    else:
        level = logging.INFO
    _configure_logging(level=level, log_file=args.log_file)

    try:
        source = resolve_source_root(args.source)
    except StorageConfigError as exc:
        logger.error("%s", exc)
        return 2
    output = args.output.resolve()
    if not source.is_dir():
        logger.error("Source directory missing: %s", source)
        return 1
    output.mkdir(parents=True, exist_ok=True)
    logger.info("Source: %s", source)
    logger.info("Output: %s", output)

    selected: list[tuple[str, str, StepFn]] = []
    for key, label, fn in BUILD_STEPS:
        if args.skip_orto and key == "orto":
            continue
        if args.only and key not in args.only:
            continue
        selected.append((key, label, fn))

    if not selected:
        logger.error("No build steps selected")
        return 1

    failures: list[str] = []
    for key, label, fn in tqdm(selected, desc="Build", unit="step"):
        logger.info("Starting %s — %s", key, label)
        t0 = time.perf_counter()
        try:
            if key == "orto" and args.allow_damaged_chunks:
                out_path = build_orto_merged(
                    source, output, allow_damaged_chunks=True
                )
            else:
                out_path = fn(source, output)
        except Exception:
            logger.exception("%s failed", key)
            failures.append(key)
            continue
        elapsed = time.perf_counter() - t0
        logger.info("Finished %s in %.1f s → %s", key, elapsed, out_path)

    if failures:
        logger.error("Failed steps: %s", ", ".join(failures))
        return 1
    logger.info("All selected builds OK (%d)", len(selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())