#!/usr/bin/env python3
"""Cold-viewport throughput at a given worker count.

Correctness guards learned the hard way:

* Tile coordinates are derived from the store's real Web Mercator extent. Hardcoded
  x/y produced a full round of 404s that still "completed" in 720 ms, which looked like
  excellent scaling and measured nothing.
* Every response must be 200 with a non-trivial body; otherwise the round is rejected
  rather than reported.
* Each round uses a disjoint set of tiles, so every request is a real cache miss.
* Concurrency is 6, matching what a browser opens per host.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, "src")

REPO = os.path.dirname(os.path.abspath(__file__))
TILES_PER_ROUND = 15
CONCURRENCY = 6
MIN_BYTES = 2000  # a blank tile is far smaller than a real one


def start_server(port: int, workers: int) -> subprocess.Popen:
    env = dict(os.environ)
    for line in open("config/.env.example"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k] = v
    env.update(
        GEOAICUBES_API_PORT=str(port),
        GEOAICUBES_API_WORKERS=str(workers),
        GEOAICUBES_API_RELOAD="false",
    )
    proc = subprocess.Popen(
        [".venv/bin/python", "-m", "geoaicubes.api.main"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(90):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).read()
            return proc
        except Exception:
            time.sleep(1)
    proc.kill()
    raise RuntimeError(f"server on :{port} did not become healthy")


def tile_grid(port: int) -> tuple[str, list[tuple[int, int, int]]]:
    """Query string plus a generous list of in-bounds tiles at z13/z14."""
    from morecantile import tms as tmsd

    webm = tmsd.get("WebMercatorQuad")
    inv = json.loads(
        urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/v1/inventory/zarr", timeout=180
        ).read()
    )
    store = next(s for s in inv["stores"] if s["id"].startswith("Geodatacube_orto"))
    query = store["tile_url_template"]["data"].split("?", 1)[1]

    # Extent is EPSG:25831; convert its centre to lon/lat to seed the tile walk.
    from pyproj import Transformer

    xmin, ymin, xmax, ymax = store["extent"]["bbox"]
    tr = Transformer.from_crs(store["extent"]["crs"], "EPSG:4326", always_xy=True)
    lon, lat = tr.transform((xmin + xmax) / 2, (ymin + ymax) / 2)

    grid: list[tuple[int, int, int]] = []
    for z in (13, 14):
        centre = webm.tile(lon, lat, z)
        for dy in range(-4, 5):
            for dx in range(-6, 7):
                grid.append((z, centre.x + dx, centre.y + dy))
    return query, grid


def fetch(url: str) -> tuple[int, int]:
    try:
        with urllib.request.urlopen(url, timeout=180) as r:
            return r.status, len(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, 0


def round_ms(port: int, query: str, tiles: list[tuple[int, int, int]]) -> float | None:
    urls = [
        f"http://127.0.0.1:{port}/tiles/zarr/tiles/WebMercatorQuad/{z}/{x}/{y}.webp"
        f"?{query}&tilesize=512"
        for z, x, y in tiles
    ]
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        results = list(pool.map(fetch, urls))
    elapsed = (time.perf_counter() - started) * 1000

    bad = [code for code, _ in results if code != 200]
    small = [size for _, size in results if 0 < size < MIN_BYTES]
    if bad or small:
        print(f"    REJECTED: {len(bad)} non-200, {len(small)} tiny bodies")
        return None
    return elapsed


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8130
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rounds = int(sys.argv[3]) if len(sys.argv) > 3 else 3

    proc = start_server(port, workers)
    try:
        query, grid = tile_grid(port)
        # Find a window of tiles that actually return data, using the first one.
        usable = grid
        timings: list[float] = []
        cursor = 0
        for index in range(rounds):
            while cursor + TILES_PER_ROUND <= len(usable):
                window = usable[cursor : cursor + TILES_PER_ROUND]
                cursor += TILES_PER_ROUND
                result = round_ms(port, query, window)
                if result is not None:
                    timings.append(result)
                    break
            else:
                break
        if not timings:
            print(f"workers={workers}: no valid round")
            return
        cold = timings[0]
        steady = timings[1:]
        median = sorted(steady)[len(steady) // 2] if steady else cold
        print(
            f"workers={workers:2d}  cold={cold:7.0f} ms"
            + (f"  steady_median={median:7.0f} ms" if steady else "")
            + f"  rounds={len(timings)}"
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
