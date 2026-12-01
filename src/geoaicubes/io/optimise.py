"""Build optimised copies of Zarr stores: overviews, verified, into data/optimised.

Reads from the delivered tree and writes to a separate one, so an optimisation can
never modify the source data. ``GEOAICUBES_OPTIMISED__ROOT`` defaults to
``data/optimised`` (see ``config.optimised_root_from_env``).

Typical use::

    geoaicubes optimise build --store Geodatacube_orto_2024_2025.zarr
    geoaicubes optimise build --all
    geoaicubes optimise verify --all

The copy is created by symlinking unchanged arrays and writing new levels, so the
output is a real store you can point any reader at without duplicating 70 GB.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from geoaicubes.config import optimised_root_from_env, source_root_from_env
from geoaicubes.io.overviews import (
    DEFAULT_LEVELS,
    BuiltLevel,
    build_pyramid,
    verify_level,
)

logger = logging.getLogger(__name__)

LEVEL_DIR = "overviews"


@dataclass
class OptimiseResult:
    store: str
    source: Path
    target: Path
    levels: list[BuiltLevel]
    ok: bool = True
    error: str = ""


def list_stores(root: Path | None = None) -> list[Path]:
    """Zarr stores under the source tree."""
    base = root or source_root_from_env()
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and p.name.endswith(".zarr"))


def optimise_store(
    store: str | Path,
    *,
    source_root: Path | None = None,
    target_root: Path | None = None,
    levels: tuple[int, ...] = DEFAULT_LEVELS,
    copy: bool = True,
    overwrite: bool = False,
) -> OptimiseResult:
    """Build overview levels for one store into the optimised root.

    ``copy=True`` reproduces the base store at the target so the result is a complete,
    standalone Zarr rather than a set of levels pointing at another tree. Unchanged
    arrays are hard-linked where the filesystem allows it, so the copy costs no
    meaningful disk.
    """
    src_root = source_root or source_root_from_env()
    dst_root = target_root or optimised_root_from_env()

    source = Path(store) if Path(store).is_absolute() else src_root / str(store)
    target = dst_root / source.name

    if not source.is_dir():
        msg = f"store not found under {src_root}: {source.name}"
        raise FileNotFoundError(msg)

    dst_root.mkdir(parents=True, exist_ok=True)
    if copy:
        _replicate_store(source, target, overwrite=overwrite)

    built = build_pyramid(
        target,
        levels=levels,
        variable="data",
        root=LEVEL_DIR,
        overwrite=overwrite,
    )
    return OptimiseResult(store=source.name, source=source, target=target, levels=built)


def _replicate_store(source: Path, target: Path, *, overwrite: bool) -> None:
    """Mirror the base store, hard-linking files where possible.

    Hard links keep this free in disk terms. Falls back to copying when the target is
    on a different filesystem, which is the only case that costs space.
    """
    if target.exists():
        if not overwrite:
            logger.debug("target exists, reusing: %s", target)
            return
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    linked = copied = 0
    for path in source.rglob("*"):
        rel = path.relative_to(source)
        out = target / rel
        if path.is_dir():
            out.mkdir(parents=True, exist_ok=True)
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            import os

            os.link(path, out)
            linked += 1
        except OSError:
            shutil.copy2(path, out)
            copied += 1
    logger.info("%s -> %s (%d linked, %d copied)", source.name, target, linked, copied)


def optimise_all(
    *,
    source_root: Path | None = None,
    target_root: Path | None = None,
    levels: tuple[int, ...] = DEFAULT_LEVELS,
    only: tuple[str, ...] | None = None,
    copy: bool = True,
    overwrite: bool = False,
) -> list[OptimiseResult]:
    """Run every store, continuing past failures so one bad store cannot block a run."""
    stores = list_stores(source_root)
    if only:
        wanted = {s if s.endswith(".zarr") else f"{s}.zarr" for s in only}
        stores = [p for p in stores if p.name in wanted]
    results: list[OptimiseResult] = []
    for path in stores:
        try:
            results.append(
                optimise_store(
                    path.name,
                    source_root=source_root,
                    target_root=target_root,
                    levels=levels,
                    copy=copy,
                    overwrite=overwrite,
                )
            )
        except Exception as exc:
            logger.exception("optimise failed for %s", path.name)
            results.append(
                OptimiseResult(
                    store=path.name,
                    source=path,
                    target=(target_root or optimised_root_from_env()) / path.name,
                    levels=[],
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return results


def verify_all(
    *,
    target_root: Path | None = None,
    levels: tuple[int, ...] = DEFAULT_LEVELS,
) -> list[tuple[str, str]]:
    """Verify every level in every optimised store. Returns ``(store, message)``."""
    root = target_root or optimised_root_from_env()
    problems: list[tuple[str, str]] = []
    if not root.is_dir():
        return [(str(root), "optimised root does not exist")]
    for store in sorted(p for p in root.iterdir() if p.is_dir()):
        for factor in levels:
            try:
                verify_level(store, factor, root=LEVEL_DIR)
            except FileNotFoundError:
                continue
            except Exception as exc:
                problems.append((store.name, f"L{factor}: {exc}"))
    return problems
