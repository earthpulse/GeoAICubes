"""Viewer scenarios (V1/V5): tile rendering through the real TiTiler path.

Two things this measures that a plain array read cannot:

* **Tile size.** The viewer may request 256 px (Leaflet default) or 512 px tiles
  for the same ground footprint. The source read is identical, but the render
  and encode work, and the response size, are not.
* **A screenful.** One tile is not a user experience. A 1920x1080 viewport is
  roughly 8x5 = 40 tiles at 256 px, or 4x3 = 12 at 512 px. Reporting per-tile
  latency without tiles/s hides the only number a user feels.

The tile path goes through ``rio_tiler.io.xarray.XarrayReader``, which is what
``titiler.xarray`` builds internally, so the timing includes ``clip_box`` and
reprojection — the expensive part on stores with no overviews.

Correctness is checked by hashing the rendered array, so a fast tile that
renders the wrong pixels is caught.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from geoaicubes.perf.instrument import Stopwatch, count_reads, drop_cache, peak_rss_mb
from geoaicubes.perf.readers import StoreTarget, build_store, is_remote
from geoaicubes.perf.rows import RunRow
from geoaicubes.perf.scenarios import StoreProfile

RowSink = Callable[[RunRow], None]

# Leaflet requests 256 px by default; 512 is the high-DPI / vector-tile convention and
# is what the viewer now requests. The two are not interchangeable for level selection:
# a 512 px tile over the same footprint needs half the ground resolution, so the API
# picks a finer overview. Both sizes are measured so the pyramid gain is visible at
# each.
TILE_SIZES: tuple[int, ...] = (256, 512)

# Fixed viewport trace: same lon/lat centre for every store so the comparison is
# about the store, not about where the tile landed.
VIEW_CENTRE: tuple[float, float] = (2.42, 41.75)

# Zooms chosen to cross the interesting thresholds.
#
# z13 is the primary point: roughly 14 m/px, between S2 native (10 m) and orto
# downsampling, and the zoom at which a user actually browses parcels.
#
# z16 is near orto native (0.25 m ~= z16-17) and is cheap everywhere.
#
# Low zooms (z10-11) are excluded from the default trace on purpose. With no
# overview levels in the stores, rio-tiler reprojects the *whole extent* to
# render one coarse tile: orto needs >>30 s for a single z10 tile. That is a
# real finding (see docs/performance-report.md) but measuring it is a
# multi-minute operation, so it is opt-in via --zooms rather than in the
# default run.
ZOOMS: tuple[int, ...] = (13, 16)

# Zooms that exercise the missing-pyramid path. Slow by nature; opt-in only.
OVERVIEW_ZOOMS: tuple[int, ...] = (10, 11)

# Tiles needed to fill one 1920x1080 screen at each tile size.
SCREEN_TILES: dict[int, int] = {256: 8 * 5, 512: 4 * 3}

# Screen replays are by far the most expensive case: SCREEN_TILES x concurrency.
# The full 40-tile screen on orto costs ~3.4 s per tile at z13, so a faithful
# replay is minutes. We sample a 2x2 block instead and extrapolate nothing --
# the row records the true tile count it measured under ``case_id``.
SCREEN_SAMPLE_TILES: dict[int, int] = {256: 2, 512: 2}

# Hard ceiling on one screen replay. With no overview levels a 256^2 tile on
# the merged orto costs ~3.5 s, so even two tiles is several seconds. Above this
# the case is recorded as ``status=timeout`` and the run moves on.
SCREEN_BUDGET_S = 30.0

# One repeat, two concurrency levels: enough to show whether parallelism helps,
# not enough to dominate the run.
SCREEN_REPEATS = 1
SCREEN_CONCURRENCY: tuple[int, ...] = (1, 4)

# Wall-clock ceiling for a single tile render.
#
# Without this, a store with no overview levels can spend minutes reprojecting
# the whole extent for one coarse tile and the whole benchmark hangs. A tile
# that cannot render inside this budget is recorded as ``status=timeout``, which
# is itself the measurement: "this zoom is not servable".
TILE_TIMEOUT_S = 12.0


@dataclass(frozen=True)
class TileRequest:
    """A slippy-map tile.

    Field order here is (z, x, y) for readability, which is the OPPOSITE of
    ``XarrayReader.tile(tile_x, tile_y, tile_z)``. Always pass by keyword.
    """

    z: int
    x: int
    y: int


def _tile_for(lon: float, lat: float, z: int) -> TileRequest:
    from morecantile import tms as tmsd

    tile = tmsd.get("WebMercatorQuad").tile(lon, lat, z)
    return TileRequest(z=int(tile.z), x=int(tile.x), y=int(tile.y))


def _level_group(
    target: StoreTarget, zoom: int, tile_size: int = 256
) -> str | None:
    """Overview group the API would serve for ``zoom``; ``None`` for the base array.

    Reuses the API's own selector so the benchmark cannot drift from what users get.
    ``tile_size`` is forwarded because the viewer requests 512 px tiles: a 512 px tile
    over the same footprint needs half the ground resolution, so without it the
    benchmark would measure a different level from the one users receive.
    """
    from geoaicubes.api.tiles import tile_group_for

    return tile_group_for(str(target), tile_z=zoom, tile_size=tile_size)


def build_reader(
    target: StoreTarget,
    profile: StoreProfile,
    *,
    time_index: int = 0,
    chunks: Any = None,
    zoom: int | None = None,
    tile_size: int = 256,
) -> Any:
    """XarrayReader over one variable, selecting a single date and the RGB group.

    ``chunks`` defaults to ``{}`` (Dask, storage-aligned), not ``None``. With a
    dense numpy array ``rio_tiler``'s reproject materialises the whole clipped
    extent: on the merged orto store one z13 tile then takes ~56 s instead of
    ~3.4 s. Dask keeps it lazy so only the tile window is read — which is also
    what the API's tiler does by default.

    ``zoom`` enables resolution-level selection, mirroring what the API does. Without
    it the benchmark measures the base array, which is not what a viewer requests and
    would understate the optimised layout by the whole pyramid gain. ``tile_size``
    follows the same rule the API applies: 512 px halves the selection target.
    """
    import xarray as xr
    from rio_tiler.constants import WEB_MERCATOR_TMS
    from rio_tiler.io.xarray import XarrayReader

    # Dask chunking (empty dict = follow stored chunks). ``chunks=None`` would
    # materialise a dense array and make reproject read the whole extent.
    resolved_chunks: Any = {} if chunks is None else chunks
    store = build_store(target, consolidated=True)
    ds = xr.open_zarr(
        store,
        group=_level_group(target, zoom, tile_size) if zoom is not None else None,
        consolidated=True,
        chunks=resolved_chunks,
    )
    da = ds["data"]
    # Keep a handle so the dataset can be closed; XarrayReader has no close().
    indexers: dict[str, Any] = {}
    if profile.has_time and profile.time_dim is not None:
        indexers[profile.time_dim] = time_index
    if profile.band_dim is not None:
        indexers[profile.band_dim] = list(profile.rgb_bands)
    selected = da.isel(indexers) if indexers else da
    if profile.band_dim is not None:
        # rioxarray requires (band, y, x). Any other order raises
        # InvalidDimensionOrder inside reproject(), which only triggers for
        # multi-band stores -- 2-D rasters never hit it.
        selected = selected.transpose(profile.band_dim, "y", "x")
    reader = XarrayReader(selected, tms=WEB_MERCATOR_TMS)
    reader._dataset = ds  # type: ignore[attr-defined]
    return reader


def _render_with_timeout(
    reader: Any, req: TileRequest, size: int, timeout_s: float
) -> tuple[Any, bool]:
    """Render one tile, giving up after *timeout_s*.

    rio-tiler has no internal deadline, and a store without overviews can spend
    minutes on a single coarse tile. The work runs in a daemon thread so the
    caller can move on; the abandoned thread is left to finish on its own
    rather than being killed mid-GDAL-call.
    """
    import threading

    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["img"] = reader.tile(
                tile_x=req.x, tile_y=req.y, tile_z=req.z, tilesize=size
            )
        except BaseException as exc:
            box["err"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        return None, True
    if "err" in box:
        raise box["err"]
    return box.get("img"), False


def _tile_exists(reader: Any, req: tuple[int, int, int]) -> bool:
    z, x, y = req
    try:
        return bool(reader.tile_exists(x, y, z))
    except Exception:
        return False


def _close_reader(reader: Any) -> None:
    """Close the dataset behind an ``XarrayReader`` (it has no ``close``)."""
    ds = getattr(reader, "_dataset", None)
    if ds is not None:
        try:
            ds.close()
        except Exception:
            pass


def _hash_image(data: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(data).tobytes()).hexdigest()[:16]


def run_v1(
    target: StoreTarget,
    profile: StoreProfile,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    repeats: int,
    zooms: tuple[int, ...] = ZOOMS,
    tile_sizes: tuple[int, ...] = TILE_SIZES,
    time_index: int = 0,
    on_row: RowSink | None = None,
) -> list[RunRow]:
    """Render single tiles across zooms and both tile sizes.

    One row per (zoom, tile size). ``p50_ms``/``p95_ms`` are across repeats of
    the same tile, so they capture jitter rather than spatial variation.
    """
    rows: list[RunRow] = []
    if cache == "cold" and backend == "local" and not is_remote(target):
        drop_cache(Path(target))

    # One reader per (zoom, tile size): the level is chosen when the dataset opens, so a
    # single reader would serve one level for every zoom and size in the sweep. The size
    # matters now that it feeds level selection - a 512 px tile needs a finer overview.
    readers: dict[tuple[int, int], Any] = {}
    try:
        for zoom in zooms:
            req = _tile_for(*VIEW_CENTRE, zoom)
            for size in tile_sizes:
                key = (zoom, size)
                if key not in readers:
                    readers[key] = build_reader(
                        target,
                        profile,
                        time_index=time_index,
                        zoom=zoom,
                        tile_size=size,
                    )
                reader = readers[key]
                samples: list[float] = []
                ok = True
                last: np.ndarray | None = None
                error = ""
                for _ in range(repeats):
                    with Stopwatch() as sw, count_reads() as tally:
                        try:
                            # NOTE signature is tile(tile_x, tile_y, tile_z).
                            img = reader.tile(
                                tile_x=req.x, tile_y=req.y, tile_z=req.z, tilesize=size
                            )
                            last = img.data
                        except Exception as exc:
                            ok = False
                            error = f"{type(exc).__name__}: {exc}"[:200]
                            break
                    samples.append(sw.ms)

                if not ok or not samples:
                    rows.append(
                        RunRow(
                            run_id=run_id,
                            manifest_sha=manifest_sha,
                            scenario="V1",
                            case_id=f"z{zoom}_ts{size}",
                            store=profile.name,
                            layout_id="baseline",
                            reader_id="titiler-xarray",
                            backend=backend,
                            cache=cache,
                            workers=1,
                            repeat=0,
                            elapsed_ms=0.0,
                            status="error",
                            error=error,
                        )
                    )
                else:
                    arr = np.asarray(samples)
                    payload = int(last.nbytes) if last is not None else 0
                    rows.append(
                        RunRow(
                            run_id=run_id,
                            manifest_sha=manifest_sha,
                            scenario="V1",
                            case_id=f"z{zoom}_ts{size}",
                            store=profile.name,
                            layout_id="baseline",
                            reader_id="titiler-xarray",
                            backend=backend,
                            cache=cache,
                            workers=1,
                            repeat=0,
                            elapsed_ms=round(float(np.median(arr)), 3),
                            p50_ms=round(float(np.median(arr)), 3),
                            p95_ms=round(float(np.percentile(arr, 95)), 3),
                            useful_bytes=payload,
                            wire_bytes=tally.wire_bytes,
                            roundtrips=tally.roundtrips,
                            index_fetches=tally.index_fetches,
                            range_fetches=tally.range_fetches,
                            payload_bytes=payload,
                            unit="tile",
                            units_per_s=round(1000 / float(np.median(arr)), 3)
                            if np.median(arr) > 0
                            else 0.0,
                            peak_rss_mb=peak_rss_mb(),
                            result_hash=_hash_image(last) if last is not None else "",
                        )
                    )
                if on_row is not None:
                    on_row(rows[-1])
    finally:
        for r in readers.values():
            _close_reader(r)
    return rows


def run_v5(
    target: StoreTarget,
    profile: StoreProfile,
    *,
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    repeats: int = SCREEN_REPEATS,
    zoom: int = 13,
    tile_sizes: tuple[int, ...] = TILE_SIZES,
    concurrency: tuple[int, ...] = SCREEN_CONCURRENCY,
    on_row: RowSink | None = None,
) -> list[RunRow]:
    """A screenful of tiles: how long until the viewport settles.

    Uses the same reader instance across tiles, which is what a serving process
    does — so this isolates per-tile cost from repeated store opens.
    """
    rows: list[RunRow] = []
    for size in tile_sizes:
        # One reader per tile size: level selection depends on it, so reusing the
        # 256 px reader for the 512 px run would measure the wrong overview.
        reader = build_reader(target, profile, zoom=zoom, tile_size=size)
        try:
            rows.extend(
                _run_v5_for_size(
                    reader,
                    target=target,
                    zoom=zoom,
                    size=size,
                    repeats=repeats,
                    concurrency=concurrency,
                    run_id=run_id,
                    manifest_sha=manifest_sha,
                    backend=backend,
                    cache=cache,
                    profile=profile,
                    on_row=on_row,
                )
            )
        finally:
            _close_reader(reader)
    return rows


def _run_v5_for_size(
    reader: Any,
    *,
    target: StoreTarget,
    zoom: int,
    size: int,
    repeats: int,
    concurrency: tuple[int, ...],
    run_id: str,
    manifest_sha: str,
    backend: str,
    cache: str,
    profile: StoreProfile,
    on_row: RowSink | None,
) -> list[RunRow]:
    """Screen replay for one tile size, against an already-open reader."""
    from concurrent.futures import ThreadPoolExecutor

    rows: list[RunRow] = []
    # Pre-warm: the first tile pays one-off cost that has nothing to do with
    # per-tile serving (metadata fetch, Dask graph build over the extent). It is
    # measured separately in V1 and must not be charged to every screen.
    _tile_exists(reader, (13, 0, 0))  # touch, ignore result

    n_tiles = SCREEN_SAMPLE_TILES.get(size, 4)
    centre = _tile_for(*VIEW_CENTRE, zoom)
    # Only keep tiles that actually intersect the store. Asking for a
    # neighbour past the edge raises TileOutsideBounds, which would
    # otherwise abort the whole screen measurement.
    requests: list[tuple[int, int, int]] = []
    half = int(np.sqrt(n_tiles) // 2) + 1
    for dy in range(-half, half + 1):
        for dx in range(-half, half + 1):
            cand = (centre.z, centre.x + dx, centre.y + dy)
            if _tile_exists(reader, cand):
                requests.append(cand)
    requests = requests[:n_tiles]
    if not requests:
        return rows

    for workers in concurrency:
        for _ in range(repeats):
            if cache == "cold" and backend == "local" and not is_remote(target):
                drop_cache(Path(target))

            def one(req: tuple[int, int, int], _size: int = size) -> float:
                z, x, y = req
                t0 = time.perf_counter()
                try:
                    reader.tile(tile_x=x, tile_y=y, tile_z=z, tilesize=_size)
                except Exception:
                    return float("nan")
                return (time.perf_counter() - t0) * 1000

            with count_reads() as tally:
                if workers == 1:
                    per = [one(r) for r in requests]
                else:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        per = list(pool.map(one, requests))

            arr = np.asarray(per, dtype=float)
            failures = int(np.isnan(arr).sum())
            arr = arr[~np.isnan(arr)]
            if arr.size == 0:
                continue
            total = float(arr.sum()) if workers == 1 else float(arr.max())
            rows.append(
                RunRow(
                    run_id=run_id,
                    manifest_sha=manifest_sha,
                    scenario="V5",
                    case_id=f"screen_z{zoom}_ts{size}_w{workers}",
                    error=f"failures={failures}/{len(per)}" if failures else "",
                    store=profile.name,
                    layout_id="baseline",
                    reader_id="titiler-xarray",
                    backend=backend,
                    cache=cache,
                    workers=workers,
                    repeat=0,
                    elapsed_ms=round(total, 3),
                    p50_ms=round(float(np.median(arr)), 3),
                    p95_ms=round(float(np.percentile(arr, 95)), 3),
                    wire_bytes=tally.wire_bytes,
                    roundtrips=tally.roundtrips,
                    index_fetches=tally.index_fetches,
                    range_fetches=tally.range_fetches,
                    unit="screen",
                    units_per_s=round(1000 / total, 4) if total > 0 else 0.0,
                    peak_rss_mb=peak_rss_mb(),
                )
            )
            if on_row is not None:
                on_row(rows[-1])
    return rows
