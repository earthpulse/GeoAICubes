# API optimisations for map visualisation (TiTiler)

How the GeoAICubes API serves XYZ map tiles through [TiTiler](https://developmentseed.org/titiler/) on top of Xarray/Zarr, and what was added on top of stock `titiler.xarray` to make the discovery viewer usable on local disks and over cloud S3.

Deliverable context: **D2.1** (viewer + tile serving). The viewer talks only to this API; it does not open Zarr in the browser. All geospatial logic lives in `src/geoaicubes/`.

| Layer | Module(s) | Problem solved |
|---|---|---|
| Pyramid data | `geoaicubes optimise`, `data/optimised/` | Full-resolution tiles over the network (minutes per tile) |
| Level-aware reader | `api/tiles.py`, `io/levels.py` | TiTiler always reads the base array unless told otherwise |
| Tile response cache | `api/tile_cache.py` | Re-render on pan/zoom/layer toggle (~90–140 ms → ~2 ms) |
| Multi-worker API | `api/main.py` | One CPU-bound worker serialises a 15–40 tile first paint |
| Inventory cache | `io/inventory_cache.py` | Every reload re-opens every store (~244 ms–7.5 s) |
| Store id resolution | `api/tiles.py` (`resolve_tile_target`) | STAC/catalog URLs stay host-agnostic |

For Zarr layout benchmarks (updated vs optimised trees), see [performance-optimised-report.md](./performance-optimised-report.md). For operator runbooks and env SSOT, see [README.md](../README.md) (sections *Inventory cache*, *API workers*, *Tile response cache*).

---

## 1. End-to-end path

```mermaid
flowchart LR
  Viewer["Viewer (Leaflet)"]
  Inv["GET /api/v1/inventory/zarr"]
  Tile["GET /tiles/zarr/tiles/.../{z}/{x}/{y}.webp"]
  InvCache["Inventory cache\n(memory + optional disk snapshot)"]
  TileCache["Tile response cache\n(ASGI middleware)"]
  Tiler["TiTiler TilerFactory"]
  Reader["LevelAwareReader"]
  Zarr["Zarr store\n(base or overviews/L*)"]

  Viewer --> Inv
  Inv --> InvCache --> Zarr
  Viewer --> Tile
  Tile --> TileCache --> Tiler --> Reader --> Zarr
```

1. **Inventory** — The UI loads layer list, band defaults, colormap/rescale hints, and a tile URL template. That list is expensive to build (opens every `*.zarr` under the configured root).

2. **Tiles** — Requests hit `TILE_MOUNT_PREFIX` (`/tiles/zarr`), TiTiler’s standard Web Mercator tile route. Before TiTiler runs, **tile cache middleware** may return a stored PNG/WebP body. Inside TiTiler, **LevelAwareReader** opens the store (possibly a `group=` overview), **rio-tiler** reads a window, reprojects to the tile grid, and encodes the image.

Stock `titiler.xarray` has no multiscale awareness: `XarrayReader` reads whatever array/group you hand it. Without pyramid levels and automatic level pick, one z13 `orto` tile measured **~3.3 s** locally on the base 0.25 m array vs **~60 ms** on `overviews/L16` (see module docstring in `api/tiles.py`). Over cloud S3 without pyramids, the same pattern reaches **tens of seconds** per tile and holds a worker thread for the whole duration.

**Prerequisite:** serve **`data/optimised`** (or the `optimised` S3 prefix), not the delivered `updated` tree, for interactive maps. The API optimisations assume reasonable bytes per tile; they cannot fix reading hundreds of megabytes per 256×256 pixel.

---

## 2. TiTiler integration: `LevelAwareReader`

**Mount:** `mount_zarr_tiler()` registers a `TilerFactory` with:

- `reader=LevelAwareReader` (subclass of `titiler.xarray.io.Reader`)
- `reader_dependency=level_reader_params`
- Extensions: `DatasetMetadataExtension`, `ValidateExtension`

**Why a reader subclass (not only FastAPI dependencies):** Level selection must happen before the dataset is opened (`Reader.__attrs_post_init__`). Hooks such as `path_dependency` do not see tile zoom; `tile_dependency` runs too late; putting `z` on `reader_dependency` breaks `/info` and `/tilejson.json` routes. The subclass reads zoom from the request path inside the dependency and sets `group` to an overview path when appropriate.

**`tile_group_for()`** (shared by API, viewer template builder, and tests):

- Explicit `?group=` is never overridden.
- `auto_level=false` or missing zoom → base array.
- Otherwise `level_from_query()` maps `(store, zoom, tilesize, level_prefer)` to a group such as `overviews/L64`.
- Failures fall back to the base array rather than failing the tile request.

**`tilesize`:** A 512 px tile covering the same ground needs half the ground resolution per output pixel, so level selection halves the target resolution when `tilesize=512`. The shipped viewer uses **512 px WebP** with **`zoomOffset: -1`**, so URL zoom is one below map zoom — same footprint as 256 px tiles, **~4× fewer requests** for the same area.

**Safety cap:** `MAX_TILE_SIZE = 2048` bounds a single render; unbounded `tilesize` would let one request monopolise a worker.

**Store URLs:** `?url=` may be a filesystem path, `s3://…`, or a **bare store id** (e.g. `Geodatacube_orto_2024_2025.zarr`). `resolve_tile_target()` maps ids through `get_store_access_from_env()` so STAC and inventory templates stay portable across deploys.

---

## 3. Level selection memoisation

`io/levels.py` caches the result of reading `multiscales.layout` and computing the level for a given query. That lookup was **~4 ms per tile** before memoisation; it is deterministic per `(store, zoom, tilesize, prefer)`. `build_level` clears the memo when pyramids are rebuilt in-process.

---

## 4. Tile response cache

**Implementation:** `TileResponseCacheMiddleware` in `api/tile_cache.py`, installed from `create_app()` via `install_tile_cache()`.

**Design choices:**

| Concern | Approach |
|---|---|
| TiTiler route shape | Middleware on the ASGI stack — tile endpoint is a factory closure; wrapping avoids forking TiTiler |
| Cache key | Parsed query dict (parameter **names** sorted; **values** keep request order — band order changes the image) |
| Stale tiles after `optimise` | `store_version()`: local `zarr.json` mtime+size; S3 uses per-process boot token (invalidate on restart) |
| Thundering herd | **Single-flight:** concurrent misses for the same key wait on one render |
| What gets stored | Only `GET` tile paths matching `.../{z}/{x}/{y}[.{ext}]`, status 200, `image/*` body |
| Eviction | Byte-bounded LRU (not entry count) — large categorical PNGs cannot evict all small tiles |
| HTTP caching | `Cache-Control` + `ETag`; `If-None-Match` → **304** |
| CORS | Middleware order: tile cache **inside** `CORSMiddleware` so replayed responses get the correct `Access-Control-Allow-Origin` |

**Measured** (optimised `orto`, warm 512 px tile, full HTTP path):

| Stage | Latency |
|---|---:|
| Cold render (read + reproject + PNG) | ~90–139 ms |
| Cache hit | ~0.0001 ms (process memory) / ~2 ms over HTTP |

A cold **1920×1080** viewport is on the order of **35** tile requests (256 px) or **15** (512 px WebP, shipped viewer). Single-flight avoids rendering the same tile twice when those requests arrive together.

**Per-worker scope:** Each uvicorn worker has its own cache. With `GEOAICUBES_API_WORKERS=8` and `GEOAICUBES_TILE_CACHE__MB=512`, budget is **~4 GiB** total; a tile may be rendered once per worker before all processes are warm.

**Observability:** `GET /health/cache` returns hits, misses, not_modified, bytes used, and budget (per process).

---

## 5. Multi-worker API (`GEOAICUBES_API_WORKERS`)

Tile work is **CPU-bound** (~130–240 ms per 512 px tile). A fitted viewport needs **15–40** tiles at once, so a single worker queues the whole first paint.

**Measured** — 15-tile cold viewport, 6 parallel connections (48-core host):

| Workers | Cold viewport | Steady median |
|---:|---:|---:|
| 1 | ~3208 ms | ~3184 ms |
| 4 | ~1813 ms | ~1357 ms |
| **8** | **~680–1465 ms** | **~920–954 ms** |
| 16 | ~1090–1148 ms | no better than 8 |

The curve flattens around **8**: wall clock is limited by client concurrency as much as core count. On a small demo VM, **2–4** workers capture most of the gain with less RAM.

**Entry point:** `python -m geoaicubes.api.main` (not raw `uvicorn …:app`) so worker count and reload are validated together.

**Reload vs workers:** Uvicorn **silently ignores** `--workers` when `--reload` is on. The entrypoint **exits with an error** if both are requested (`GEOAICUBES_API_RELOAD=true` + workers > 1).

**Benchmark script:** `scripts/bench_workers.py` — derives tile coordinates from the store extent and rejects rounds with non-200 or tiny bodies (guards against bogus “fast” 404 runs).

```bash
.venv/bin/python scripts/bench_workers.py 8200 8 3
make api-workers          # WORKERS=8, no reload
make api                  # reload + 1 worker (development)
```

Defaults: code default **1** worker; **8** in `config/.env.example` and Compose for production-shaped demos.

---

## 6. Inventory cache

`GET /api/v1/inventory/zarr` drives viewer startup. `list_zarr_inventory()` opens every store for capabilities, levels, and tile templates.

| Backend | Cold build | Warm / validated hit |
|---|---:|---:|
| Filesystem | ~244 ms | **~3 ms** |
| S3 / OVH | ~7.5 s | **~3 ms** |

A plain TTL cache would miss new stores or post-`optimise` pyramids. This cache is **validated**:

1. Always run cheap discovery (`iterdir` / LIST).
2. If store id set changed → full rebuild.
3. Else compare per-store token: local `zarr.json` mtime+size, or S3 `ETag`+size (updates when `optimise` re-consolidates metadata).
4. Only changed tokens trigger rebuild.

**TTL** (`GEOAICUBES_INVENTORY_CACHE__TTL_S`, default **30**): inside the window, repeated reloads skip even token checks. `?refresh=true` forces rebuild (`make inventory-export` uses this).

**S3 validation** runs HEADs concurrently (thread pool, up to 8 workers) — ~280 ms vs ~1.1 s serial for four stores.

**Multi-worker:** In-memory cache is per process; without sharing, the first request on each worker pays full cold cost (~250 ms spikes on 4 workers). A small JSON snapshot under `GEOAICUBES_INVENTORY_CACHE__DIR` (default system temp) is written atomically and read by other workers after the **same** validation — spikes drop to ~10 ms on follow-up workers.

**Per-store route:** `GET /inventory/zarr/{id}` is served from the warm list when possible, avoiding redundant `probe_reads=True` opens the viewer used to trigger per store.

---

## 7. Viewer-facing transport choices (API contract)

These are not server-only tweaks; they change what the API is asked to render:

| Choice | Effect |
|---|---|
| 512 px WebP + `zoomOffset: -1` | ~15 vs ~35 requests per viewport; ~40% less render time vs 256 px PNG; ~5.7× less payload (measured on `orto`) |
| Categorical layers stay PNG | WebP loss would blur class boundaries off-legend |
| `updateWhenIdle: true` | Pan defers tile loads until `moveend` — fewer wasted renders; aborted tiles still warm the cache for return visits |

Encode paths and read tiling (4096 px windows, empty-time dropping during builds) live in the Zarr build pipeline; they keep peak memory bounded when producing optimised stores the API reads.

---

## 8. Configuration reference

From `config/.env.example` (see also `src/geoaicubes/config.py`):

| Variable | Default (shipped) | Role |
|---|---|---|
| `GEOAICUBES_API_WORKERS` | `8` | Uvicorn worker processes |
| `GEOAICUBES_API_RELOAD` | `false` | Must be false for multi-worker |
| `GEOAICUBES_TILE_CACHE__ENABLED` | `true` | Toggle tile middleware |
| `GEOAICUBES_TILE_CACHE__MB` | `512` | Per-worker byte budget |
| `GEOAICUBES_TILE_CACHE__MAX_AGE_SECONDS` | `86400` | `Cache-Control` for browsers/CDN |
| `GEOAICUBES_INVENTORY_CACHE__ENABLED` | `true` | Toggle inventory caching |
| `GEOAICUBES_INVENTORY_CACHE__TTL_S` | `30` | Validation throttle |
| `GEOAICUBES_INVENTORY_CACHE__DIR` | (tmp) | Shared inventory snapshot for workers |
| `GEOAICUBES_LOCAL__ROOT` / S3 prefix | `data/optimised` / `optimised` | Store tree the tiler opens |

Disable tile cache: `GEOAICUBES_TILE_CACHE__MB=0` or `GEOAICUBES_TILE_CACHE__ENABLED=false`.

---

## 9. How the pieces combine (typical session)

1. User opens the viewer → **inventory cache** (validated) → UI renders in milliseconds after first warm.
2. Map requests 15 WebP tiles → **8 workers** render different tiles in parallel; **single-flight** deduplicates duplicate keys in one viewport.
3. User pans away and back → **tile cache** serves most tiles from memory; browser may **304** on `ETag`.
4. Operator runs `geoaicubes optimise` → `zarr.json` changes → inventory and tile keys invalidate via version tokens without restarting the API (after TTL/validation).

---

## 10. Related files

| File | Responsibility |
|---|---|
| `src/geoaicubes/api/app.py` | App factory, CORS, middleware order, mount tiler |
| `src/geoaicubes/api/tiles.py` | TiTiler factory, `LevelAwareReader`, level dependency |
| `src/geoaicubes/api/tile_cache.py` | Tile ASGI cache |
| `src/geoaicubes/api/main.py` | Uvicorn workers / reload policy |
| `src/geoaicubes/io/inventory_cache.py` | Inventory TTL + validation + disk snapshot |
| `src/geoaicubes/io/levels.py` | Zoom → overview group |
| `src/geoaicubes/io/render.py` | Default TiTiler query params from Zarr metadata |
| `tests/unit/test_tile_cache.py` | Cache key semantics |
| `tests/unit/test_inventory_cache.py` | Validation, multi-worker snapshot |
| `tests/unit/test_tiler_levels.py` | Reader dependency / level hook |

Tests document edge cases that motivated the design (query canonicalisation, reload+workers refusal, stale snapshot after `zarr.json` touch).