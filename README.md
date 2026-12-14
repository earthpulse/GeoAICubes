# GeoAICubes

ICGC GeoDataCubes and related [datacloud](https://datacloud.icgc.cat/datacloud/) assets.

## First run

After [setup](#setup), run `uv run geoaicubes --help` and `make check`.
For a local demo, place the optimised Zarr stores under `data/optimised/` or configure the
[cloud stack](#cloud-stack-read-the-stores-from-a-remote-bucket).
Start the [local stack](#local-stack) with Docker Compose using `make up-d`.
Check the [API health](http://localhost:8000/health), open the
[inventory](http://localhost:8000/api/v1/inventory/zarr) and select a layer
in the [viewer](http://localhost:5173). Verify that tiles appear at different
zoom levels. See the [viewer test](tests/e2e/scenarios/ui.md) for details.
Stop the local stack with `make down`.

Source and optimised cubes, overviews, predictions, model weights, raw benchmark
runs and credentials are supplied separately. Keep credentials in local environment
files. The reports in this repository describe previous runs.

## Project layout

| Path | Purpose |
|------|---------|
| `src/geoaicubes/` | Python library (shared by notebooks, API, exports, benchmarks) |
| `config/` | Env templates (`config/.env.example`, `config/.env.compose-*` for compare stacks); optional `inventory-export.json` |
| `deploy/` | Compose (`docker-compose.yml`, `docker-compose.ports-updated.yml`), Dockerfiles |
| `apps/viewer/` | Web viewer UI (talks to the API only) |
| `tests/` | `pytest` (`integration/`, `unit/`) and e2e UI catalog (`e2e/`) |
| `notebooks/` | Data inventory (00), updates (01), benchmarks (02), AI (03) and openEO (06) |
| `docs/` | [Benchmark instructions](docs/performance-benchmarks.md), [baseline](docs/performance-report.md) and [optimised results](docs/performance-optimised-report.md) |
| `scripts/` | Data preparation and deployment checks |
| `catalog/` | STAC catalogue |
| `data/` | Downloaded datasets (gitignored) |

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (macOS/Linux example):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync                    # API, CLI, tests (no PyTorch)
uv sync --extra notebooks  # + Jupyter / RF–UNet notebook stack
```

Quality checks (also on GitHub Actions for `main` / PRs):

```bash
make check
```

## Local stack

```bash
make help
make api          # FastAPI on :8000
make ui           # Vite viewer on :5173 (bun install in apps/viewer first)
make up-d         # API + UI + MinIO in Docker
```

| Service | Command | URL |
|---------|---------|-----|
| API | `make api` | http://localhost:8000/health · OpenAPI http://localhost:8000/docs |
| Inventory | (API up) | `GET /api/v1/inventory/zarr` |
| Tiles | (API up) | `/tiles/zarr/tiles/WebMercatorQuad/{z}/{x}/{y}.png?...` |
| Change tiles | (API up) | `/tiles/change/WebMercatorQuad/{z}/{x}/{y}.png?a_url=…&b_url=…` |
| Viewer | `make ui` | http://localhost:5173 |
| MinIO (optional) | `make minio-up` | S3 :9000, console :9001 |

Compose: `deploy/docker-compose.yml` with env template `config/.env.example`.

### Cloud stack: read the stores from a remote bucket

`make cloud-up` runs the same API + viewer against S3 instead of `data/`. It uses
`deploy/docker-compose.cloud.yml` plus the credentials in `config/.env`.

```bash
cp config/.env.example config/.env     # if you have not already
# fill in the GEOAICUBES_S3__* block: endpoint, bucket, prefix, access key, secret
make cloud-up        # foreground
make cloud-up-d      # background
make cloud-logs
make cloud-down
```

Preflight (`scripts/check-cloud-env.sh`) fails with a specific message rather than
starting a stack that cannot work:

| Problem | What it says |
|---|---|
| `config/.env` missing | how to create it, and that it is gitignored |
| Still `geoaicubes-dev-only` | which variables are placeholders |
| Endpoint points at `localhost`/`minio` | that this is the MinIO container, not a remote bucket |

Credential variables use `${X:?message}` in the overlay, so a missing key aborts
`docker compose` by name rather than falling through to the base file's MinIO defaults
and producing a stream of 403s. A consequence worth knowing: **any** compose command
that includes the overlay fails without credentials, so `cloud-down` deliberately runs
`docker compose -p geoaicubes-cloud down --remove-orphans` with no overlay and no env
file. Teardown has to work when the config is broken — that is when it is needed.

MinIO is disabled in this stack via a never-activated profile, so it does not hold
`:9000`/`:9001`. Only `api` and `ui` start, publishing `:8000` and `:5173`.

**Point it at `optimised`, not `updated`.** Measured against `s3.gra.perf.cloud.ovh.net`
for one z13 `orto` tile:

| Prefix | Overview level | Tile latency |
|---|---|---:|
| `updated` | none (base 0.25 m) | **56 091 ms** |
| `optimised` | `overviews/L64` | **1 378 ms** |

`updated` has no pyramids, so every tile reprojects full resolution over the network —
40× slower, and the API holds a worker thread for the whole minute. Both prefixes exist
in the bucket; `updated` is there as the baseline, not as something to browse.
`check-cloud-env.sh` prints this warning when the prefix is `updated`.

Expected timings against OVH with `optimised` (measured, one process):

| | Cold | Notes |
|---|---:|---|
| `/api/v1/inventory/zarr` | ~7.5 s | was 42.6 s before inventory stopped opening every overview |
| first tile | ~1.4–1.7 s | store open + pyramid level read over the network |
| repeat tile | ~2 ms | tile cache |

The inventory is the slow part, not the tiles: it opens all four stores to read their
metadata. That is a fixed startup cost, and the viewer tolerates it (120 s timeout).

The stack uses `--project-name geoaicubes-cloud`, so it does not replace a running
`make up` stack's containers. It does share host ports `:8000`/`:5173`, so the port
check refuses to start while another stack holds them — stop that one first.

### Inventory cache

`GET /api/v1/inventory/zarr` opens every store to read its metadata, and the viewer
calls it on **every page reload**:

| Backend | Cold | Cached |
|---|---:|---:|
| filesystem | 244 ms | **2.9 ms** |
| S3 / OVH | ~7 500 ms | **~3 ms** |

A plain TTL would break "pick up new data", so the cache is **validated**, not merely
expired:

1. Store discovery always runs (one `iterdir` / LIST).
2. If the set of store ids changed → rebuild.
3. Otherwise compare a version token per store: `mtime`+size of `zarr.json` locally, or
   S3 `ETag`+size. Both change when `optimise` re-consolidates metadata, which it writes
   last.
4. Only a changed token rebuilds.

Verified cases (TTL forced to 0 so validation runs every call):

| Scenario | Behaviour |
|---|---|
| unchanged | 1 ms, no rebuild |
| `zarr.json` touched | rebuild |
| store added | rebuild, new store visible |
| store removed | rebuild |

`GEOAICUBES_INVENTORY_CACHE__TTL_S` (default 30) bounds how often validation runs at all,
so a burst of reloads is free. `?refresh=true` forces a rebuild; `make inventory-export`
does that automatically, because a snapshot must not be stale.

**With multiple workers** the memory cache is per process, so without help each worker
rebuilds once — measured against 4 workers: `254, 8, 7, 7, 253, 243, 9, 7 ms`. The built
inventory is therefore also written to a small JSON file
(`GEOAICUBES_INVENTORY_CACHE__DIR`, default `<tmp>/geoaicubes`), which a cold worker reads
and **validates with the same token** before using. Same run afterwards:
`255, 10, 7, 8, 22, 26, 9, 8 ms` — no 250 ms spikes. The disk copy can only save work; it
cannot serve data that no longer matches the stores.

The per-store detail endpoint (`/inventory/zarr/{id}`) is served from the warm entry. It
used to reopen the store with `probe_reads=True` on every call, which the viewer did once
per store at startup.

### API workers

Tile rendering is CPU-bound (130–240 ms per 512 px tile) and a fitted viewport needs
15–40 tiles, so one worker serialises the first paint. Measured, 15-tile cold viewport,
6 parallel connections (48-core host):

| Workers | Cold viewport | Steady median |
|---:|---:|---:|
| 1 | 3208 ms | 3184 ms |
| 4 | 1813 ms | 1357 ms |
| **8** | 680–1465 ms | **920–954 ms** |
| 16 | 1090–1148 ms | 726–1319 ms |

**The curve flattens at 8 and 16 is no better.** Beyond 8 the wall clock is limited by
request concurrency rather than core count, so more processes buy nothing. Reproduce on
the deployment hardware — core count changes where it saturates:

```bash
.venv/bin/python scripts/bench_workers.py 8200 8 3
```

`scripts/bench_workers.py` derives tile coordinates from the store's real extent and
rejects any round containing a non-200 or a suspiciously small body. Both guards exist
because a first attempt with hardcoded coordinates returned nothing but 404s, which
"finished" in 720 ms and looked like excellent scaling.

`GEOAICUBES_API_WORKERS` ships as **8** in `config/.env.example` and Compose. The
*code* default is 1: an unconfigured `geoaicubes.api.main` (a test, a script) serves a
single process rather than forking eight. Two constraints, both enforced rather than left
to fail silently:

- **Uvicorn ignores `--workers` when `--reload` is on.** `geoaicubes.api.main` raises
  instead of appearing to honour the setting, which is why Compose runs
  `python -m geoaicubes.api.main` rather than the `uvicorn` CLI.
- **The tile cache is per process.** Memory is `workers × GEOAICUBES_TILE_CACHE__MB` =
  8 × 512 MiB ≈ **4 GiB**, and each worker warms independently, so a tile is rendered
  once per worker before it is cached everywhere. That is a cost, not a correctness
  problem. On a 2-vCPU demo VM, 2–4 workers captures most of the gain for a quarter of
  the memory.

`make api` uses reload + 1 worker; `make api-workers` (or `WORKERS=8 make api-workers`)
runs a multi-worker server for measuring first paint.

### Viewer says "API unreachable" but the API logs look healthy

These are two different network namespaces, and the logs cannot tell them apart:

| What you see | Where it came from |
|---|---|
| `GET /health 200 OK` from `127.0.0.1:xxxxx` | the **container's own healthcheck** |
| `GET /tiles/... 200 OK` from `172.23.0.1:xxxxx` | the **host gateway** = a real browser |

So a stream of `200 OK` proves the app works *inside* the container, nothing more. The
viewer calls the API from **your browser**, so host `:8000` must be published. Run:

```bash
make check-stack        # container state AND host reachability, separately
```

Common causes, in order:

1. **Port not published** — `docker compose ps` shows `8000/tcp` without a `->`. A stale
   container from an interrupted `make up` (Ctrl-C) is the usual reason; `make down` first.
2. **IPv6 vs IPv4** — `localhost` resolving to `::1` while nothing listens there. The
   browser reports this identically to a closed port. `make check-stack` tests both and
   says which failed; `VITE_API_BASE_URL=http://127.0.0.1:8000` sidesteps it.
3. **A native `make api`/`make ui` already holds the port**, so the container fails to
   bind. `make check-stack` reports the conflict.

`ERR_CONNECTION_REFUSED` is always TCP-level: no process accepted the connection. It is
never CORS (that appears as a CORS error with a response) and never the tile cache.

The viewer now shows the failing URL and aborts after 15 s instead of hanging on
"Health…" indefinitely, so this state is visible rather than silent.

### Side-by-side compare stacks (updated vs optimised)

Run **two independent Compose projects** so you can pan/zoom the same layers in two browser tabs and compare tile latency (optimisation work). Each stack is API + viewer + MinIO; both bind-mount host `data/` and differ only in `GEOAICUBES_COMPOSE_LOCAL__ROOT`.

| | **optimised** (default) | **updated** (secondary) |
|---|-------------------------|-------------------------|
| Compose project (`-p`) | `geoaicubes-optimised` | `geoaicubes-updated` |
| Env file | `config/.env.compose-optimised` | `config/.env.compose-updated` |
| Zarr root (container) | `/data/optimised` | `/data/updated` |
| Viewer | http://localhost:5173 | http://localhost:5174 |
| API | http://localhost:8000/health | http://localhost:8001/health |
| MinIO console | http://localhost:9001 | http://localhost:9011 |

```bash
# Prerequisites: data/updated (make / build_data_updates) and data/optimised (geoaicubes optimise)
make compare-up
# Open both viewers; use the same layer and zoom in each tab; watch Network or subjective pan speed.

make compare-logs-updated    # or compare-logs-optimised (one terminal each)
make compare-down
```

**Do not** run `make up-d` at the same time as compare stacks — default Compose uses the same host ports (`:8000`, `:5173`, `:9000`). Stop the default stack first (`make down`).

The **updated** stack adds `deploy/docker-compose.ports-updated.yml` (second `-f` file) so host ports do not clash (`ports: !override` replaces base mappings; Compose otherwise appends both). The UI image gets `VITE_API_BASE_URL=http://localhost:8001` at build time and via container `environment` so the viewer on `:5174` talks to the right API. Both APIs allow CORS from `:5173` and `:5174`.

Equivalent manual commands:

```bash
docker compose -f deploy/docker-compose.yml \
  --env-file config/.env.compose-optimised -p geoaicubes-optimised up -d --build

docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.ports-updated.yml \
  --env-file config/.env.compose-updated -p geoaicubes-updated up -d --build
```

Discovery is **filesystem** in both env files (MinIO is started but not required for local tile reads). To test S3 paths instead, switch `GEOAICUBES_DISCOVERY_MODE` and align `GEOAICUBES_S3__PREFIX` per tree (`updated` vs `optimised`) and upload with the bucket console on the matching MinIO port.

See also [Optimised stores](#optimised-stores-dataoptimised).

### Storage

Runtime settings: `src/geoaicubes/config.py` — **no implicit Zarr paths**. Copy `config/.env.example` to `.env` (or export the same vars) before CLI, API, Compose, or `make test`. Set `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` at minimum. Notebooks/scripts may pass an explicit path via `get_local_data_settings(path)` or `StoreAccess.filesystem(path)` without touching env.

| Mode | `GEOAICUBES_DISCOVERY_MODE` | Zarr root |
|------|-----------------------------|-----------|
| Native dev | `filesystem` (default) | `GEOAICUBES_LOCAL__ROOT` (required) |
| S3 / MinIO | `s3` | `s3://{bucket}/{prefix}/{store}.zarr/` (`GEOAICUBES_S3__*`; prefix required) |

MinIO in Compose bind-mounts host `data/` in-place. The API container uses `GEOAICUBES_COMPOSE_LOCAL__ROOT` from the env file (default `/data/optimised`).

### Logging

`GEOAICUBES_LOG_LEVEL` (default `INFO`) — shared format via `geoaicubes.logging_config` for CLI and API.

### Inventory snapshot

```bash
make inventory-export   # writes config/inventory-export.json (API must be up for live fetch)
```

## Optimised stores (`data/optimised`)

`geoaicubes optimise` builds resolution levels for the demo cubes and writes them to a
**separate** tree, so the delivered data under `GEOAICUBES_LOCAL__ROOT` is never
modified. After building levels, use **`make compare-up`** to open viewers on
`data/updated` vs `data/optimised` in parallel (see [Side-by-side compare stacks](#side-by-side-compare-stacks-updated-vs-optimised)).

| Setting | Default | Meaning |
|---|---|---|
| `GEOAICUBES_LOCAL__ROOT` | `data/optimised` | API / viewer / Compose demo tree |
| `GEOAICUBES_SOURCE__ROOT` | `data/updated` | Source stores for `geoaicubes optimise` (read-only) |
| `GEOAICUBES_OPTIMISED__ROOT` | `data/optimised` | Where optimise writes levels |

```bash
# One store
uv run geoaicubes optimise build --store Geodatacube_orto_2024_2025.zarr --levels 8,64

# Everything, rebuilding levels that already exist
uv run geoaicubes optimise build --all --levels 8,64 --overwrite

# Catch a level that would render blank
uv run geoaicubes optimise verify --levels 8,64

uv run geoaicubes optimise list
```

Each store is reproduced at the target by **hard-linking** the existing arrays (no
meaningful extra disk) and levels are added as subgroups:

```
data/optimised/Geodatacube_orto_2024_2025.zarr/
├── data/                 # L0, hard-linked
└── overviews/
    ├── L8/data           # 2 m from a 0.25 m parent
    └── L64/data          # 16 m
```

Two levels cover the demo zoom range: **L8** (2 m) for z14–z16 and **L64** (16 m) for
z10–z13. A six-level ladder adds ~33 % storage for zooms nothing requests.

Measured on `orto` through the rio-tiler path, one z13 tile:

| Served from | Latency | Round-trips | Bytes |
|---|---:|---:|---:|
| L0 0.25 m | 3268 ms | 1800 | 795.7 MB |
| L64 16 m | **60 ms** | **8** | **0.66 MB** |

Levels must be **subgroups**, not sibling arrays: a sibling with a different `y`/`x`
size makes `xr.open_zarr` raise `conflicting sizes for dimension 'y'`. Each level also
needs its own `GeoTransform` — one that inherits the parent's writes fine and then
renders blank, which is what `optimise verify` catches.

### Serving levels

`rio-tiler`'s `XarrayReader` has no multiscale support: it reads whatever array it is
handed. So `api/tiles.py` exposes `tile_group_for(src_path, tile_z=...)`, which maps
zoom to a level from the levels' real resolutions:

| Zoom | Source resolution | Level served |
|---|---|---|
| 10–12 | 1 m (`cobertes`, `nDSM`) | `overviews/L64` or `L8` |
| 13–14 | 1 m | `overviews/L8` |
| 16+ | 1 m | base array (native) |
| 10–11 | 10 m (`s2`) | `overviews/L8` |
| 12+ | 10 m (`s2`) | base array |

A level is only used when its resolution is **at least as fine as** the tile's, so
`s2` at z13 reads its 10 m base rather than upsampling an 80 m overview. An explicit
`?group=` always wins, and `auto_level=false` disables selection. The inventory
advertises the available levels per store in a `levels` field.

Selection is memoised (`io/levels.py`): it is deterministic per `(store, zoom,
tilesize, prefer)` and reading `multiscales.layout` cost 4.1 ms on every request
before it was cached. `build_level` clears the memo, so a process that builds a
pyramid and then serves it does not keep a decision made before the levels existed.

`tilesize` participates in the selection because a 512 px tile needs half the ground
resolution of a 256 px one for the same footprint. That is what makes the viewer's
`tileSize: 512` + `zoomOffset: -1` land on exactly the level the 256 px configuration
would have picked — same bytes read, a quarter of the requests.

### Tile response cache

A repeated tile — same `z/x/y`, store version, bands, time, rescale and output format —
is served from memory rather than re-rendered (`api/tile_cache.py`). Measured on
`orto`: **139 ms → ~2 ms**.

| Piece | Why it is not just `hash(url)` |
|---|---|
| Canonical key | Query is parsed, so parameter *order* does not create a duplicate entry |
| Repeated values keep order | `sel=bands=RED&sel=bands=GRN` and the reverse are different images |
| Store version in the key | `optimise` rewrites `overviews/` in place; without it a rebuild serves stale tiles forever |
| Single-flight | A cold 1920×1080 viewport is ~35 concurrent misses of the same tile |
| `Cache-Control` + `ETag` | Lets the browser skip the request; `If-None-Match` gets a `304` |

Sized by **bytes**, not entries, so one store's large PNGs cannot evict another's:
512 MiB ≈ 3000 tiles ≈ 75 viewports at 113 KiB/tile.

```bash
curl -s localhost:8000/health/cache   # hits, misses, bytes, budget
```

### Change tiles (on-the-fly diff)

`GET /tiles/change/WebMercatorQuad/{z}/{x}/{y}.png` renders the difference between two
reads of (possibly) two stores as one 0/1 tile. Both sides are named with an `a_`/`b_`
prefix, so a store can be compared against **itself at another date**:

```bash
curl -s -D - -o /tmp/change.png \
  "localhost:8000/tiles/change/WebMercatorQuad/14/8289/6092.png\
?a_url=GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr&a_variable=data&a_sel=time=2023-01-01\
&b_url=GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr&b_variable=data&b_sel=time=2024-01-01\
&tilesize=512"
# X-Geoaicubes-Change-Comparable / X-Geoaicubes-Change-Changed report the pixel counts
```

In the viewer it is the **Change detection** panel on the focused side: pick a target
and the **Layer / Change** switch below it flips that pane between its own imagery and
the diff. The other pane keeps showing imagery throughout. The target is remembered
while toggled off, so flipping back does not ask for the date again.
The diff itself lives in `processing/change.py` (shared with the materialised D2.2
change map), the route in `api/change_tiles.py`.

| Decision | Reason |
|---|---|
| `1` changed / `0` same / transparent elsewhere | `0` is fully transparent so the basemap (or the other pane) reads through unchanged area |
| PNG only, `webp` → 400 | rio-tiler's WebP is lossy at q75 and would blend the 0/1 boundary into off-legend colours |
| One shared pyramid level for both sides | `overviews/L8` is 8 m in `cobertes` but 2 m in `orto`; levels are paired by *resolution*, not by name, or every class boundary reads as change |
| Background classes excluded | `0` is "No data / background" and the stores carry no `_FillValue`, so without this "newly mapped" is reported as "reclassified" |
| Cache key versions **every** `*_url` | a two-store tile must invalidate when *either* store is rebuilt, not just the first |
| Out-of-bounds → transparent 200 | the pair can have different extents; Leaflet shows a broken tile for anything else |

Cost: one change tile reads **two** windows, so a cold viewport is ~2× a normal one.
Warm it is ~2 ms, and a flat mask compresses to ~1–4 KiB.

Disable with `GEOAICUBES_TILE_CACHE__MB=0` or `GEOAICUBES_TILE_CACHE__ENABLED=false`.

**Viewer transport.** The map requests 512 px WebP at `zoomOffset: -1`, so the URL zoom
is one below the map zoom and the footprint is unchanged. Measured over a cold
1920×1080 viewport at map zoom 13 on `orto`:

| Configuration | Requests | Render | Payload |
|---|---:|---:|---:|
| 256 px PNG (Leaflet default) | 35 | 5343 ms | 4.13 MiB |
| **512 px WebP (shipped)** | 15 | **3217 ms** | **0.72 MiB** |
| 512 px PNG | 15 | 3560 ms | 6.99 MiB |

So: ~40 % less render time and **5.7× less traffic**. PNG at 512 px is the one
configuration to avoid — it costs more bytes than the 256 px path it replaces.

Categorical layers stay PNG: rio-tiler's WebP is lossy by default, so class
boundaries would blend into colours that are not on the legend.

Panning is deferred to `moveend` (`updateWhenIdle: true`), which stops a slow drag
from queuing several viewports of tiles that are discarded on arrival. Zoom still
fires immediately, and Leaflet aborts the superseded tiles itself
(`TileLayer._abortLoading`); the API does not cancel the work, it finishes and populates
the cache, so panning back is instant.

Building is bounded in memory: reads happen in 4096 px 2-D tiles, not whole dates.
A 0.25 m `orto` date is 37 GiB, and a row strip across its 128000-px width forces a
full shuffle per strip (measured 0.62 s each, ~50 min per store). Tiling brings that
to ~4 min at ~1 GiB peak.

Empty time steps are dropped while building (`s2` is shaped 240 with 22 real
acquisitions).

### GeoZarr metadata

Every built store also carries OGC GeoZarr convention attributes, written additively
alongside the `geoaicubes_*` keys:

```bash
uv run geoaicubes optimise geozarr --all          # or --store NAME
```

Three conventions are declared in `zarr_conventions`:

| Convention | Key | Content |
|---|---|---|
| `multiscales` | `multiscales.layout` | levels with `derived_from` and relative `transform.scale` |
| `proj` | `proj:code` | `EPSG:xxxx` |
| `spatial` | `spatial:transform`, `spatial:bbox` | absolute affine per level |

`spatial:transform` is the 6-element GDAL-ordered affine `[dx, 0, x0, 0, dy, y0]`.
The per-level absolute transform is the piece our first pyramid build got wrong, which
is why `optimise verify` asserts it.

Pinned to spec **v0.1** — classification *Pilot*: the schema URL carries a version tag
and v1 is expected before the end of 2026 with breaking changes possible, so re-pinning
is a metadata-only update. The convention is designed to be safely ignorable, so
non-GeoZarr readers (including `rio-tiler`) are unaffected; a test asserts this.

The tiler reads `multiscales.layout` when present — one metadata read carrying each
level's resolution, instead of opening every group — and falls back to directory
scanning for stores built before this existed.

## STAC catalog (`catalog/`) and STAC API (`/api/v1/stac`)

Two artefacts from one metadata source:

| | What it is | Where |
|---|---|---|
| **Static catalog** | A tree of JSON documents. Any host serves it; publishable to S3/EOTDL. | `catalog/` (committed) |
| **STAC API** | A *service* over those same files: Landing Page, conformance, collections, items. | `GET /api/v1/stac` |

The API is a view, not a second catalog — it reads the committed files, so the two
cannot drift. It implements **Core + Collections**, matching the
[EOTDL STAC API](https://api.eotdl.com/stac):

```
GET /api/v1/stac                                    Landing Page (conformsTo + links)
GET /api/v1/stac/conformance                        conformsTo
GET /api/v1/stac/api                                OpenAPI (service-desc)
GET /api/v1/stac/api.html                           Swagger UI (service-doc)
GET /api/v1/stac/collections                        collections
GET /api/v1/stac/collections/{cid}                  one collection
GET /api/v1/stac/collections/{cid}/items            FeatureCollection
GET /api/v1/stac/collections/{cid}/items/{itemId}   one Item (GeoJSON)
GET /api/v1/stac/catalog.json                       the static documents, unchanged
```

A bare `/api/v1/stac/` returns the Landing Page, not a 404 — that root URI is a
resource in STAC API, and its `conformsTo` is how a client knows what it may ask for.

`GEOAICUBES_STAC__API=false` disables the API layer and serves the files only.

Item Search is deliberately **not** declared: it would oblige a `/search` endpoint and
switch STAC Browser into search mode, which has nothing to filter here.

```bash
make stac-build         # uv run geoaicubes stac build
make stac-validate      # stac-valid over every document
make stac-validate-api  # official conformance suite (API must be running)
make stac-inspect STORE=data/optimised/Geodatacube_orto_2024_2025.zarr
```

**The generator is not tied to these four stores.** It reads what a store can prove
and takes only the rest as input, so a new cube is a rebuild, not a code change:

| Read from the Zarr store | Supplied, because a store cannot know it |
|---|---|
| CRS (`spatial_ref`, `proj:code`, WKT) | `title`, `description` |
| Extent, shape, pixel size | `license` |
| Pyramid levels (`multiscales.layout`) | `datetime` **only when there is no time axis** |
| Dimensions and coordinate labels | `classes` legend for a categorical raster |
| Band labels, `p2`/`p98` stretch (`geoaicubes stats`) | `rgb_bands` if common names are ambiguous |
| Nodata (`_FillValue`) | `nodata` override if metadata disagrees with the data |
| Datetime range (from `time`) | `platform`, `instrument`, `provenance` |

`stac build` prompts for the gaps when run interactively and accepts every one as a
flag otherwise (`--store`, `--base-url`, `--no-interactive`). Library callers get the
same thing: `geoaicubes.stac.build_catalog_tree(CatalogSpec, [StoreSpec, ...], out)`.

Run `stac inspect <store>` to see, before writing anything, whether a cube is fully
describable and which parameters you still need to supply.

**STAC Browser.** Point it at either the Landing Page (API) or the static root:

```bash
# API: enables conformance-aware behaviour
SB_catalogUrl="http://localhost:8000/api/v1/stac" npm start

# Static catalog (if the API layer is disabled or hosted elsewhere)
SB_catalogUrl="http://localhost:8000/api/v1/stac/catalog.json" npm start
```

The hosted instance works too — `https://planetlabs.github.io` is in the default
`GEOAICUBES_CORS_ORIGINS`, and `make api` sources `config/.env.example`.

### URLs: relative by default, so the artefact is portable

The committed catalog contains **no host**. Document links are relative
(`items/x.json`, `catalog.json`), so the same files are correct on localhost, staging
and the public deployment with no rebuild. `stac-js` resolves them against each
document's own URL, and STAC Browser derives `catalogUrl` from the root link.

Two exceptions, both deliberate:

| Link | Form | Why |
|---|---|---|
| `xyz` (web map) | `/tiles/zarr/tiles/...?url=<store id>` | `StacLayer` uses it **as written**, never absolutised. The tiler resolves the store id server-side, so the template is host-independent and does not leak where bytes live. |
| `assets[].href` | `/data/<store>/` or `s3://...` | A Zarr store is a directory, not a file, so it has no honest relative form. |

To serve the `assets` hrefs over HTTP, the API mounts the Zarr tree read-only at
`/data` when `GEOAICUBES_STAC__SERVE_DATA=true`. Without that, assets fall back to the
`GEOAICUBES_S3__*` bucket URI (which is what you want once the cubes are on EOTDL).

If the catalog is served from a **different origin** than the API (a CDN, an S3 static
site, or STAC Browser on another host), set `GEOAICUBES_STAC__BASE_URL` to that origin
and every link becomes absolute:

```bash
GEOAICUBES_STAC__BASE_URL=https://cubes.example.org make stac-build
# -> https://cubes.example.org/api/v1/stac/items/....json
#    https://cubes.example.org/tiles/zarr/tiles/{z}/{x}/{y}.png?url=...
```

The browser origin must be listed in `GEOAICUBES_CORS_ORIGINS`, since tiles are fetched
from the browser.

GeoDataCubes source: https://datacloud.icgc.cat/datacloud/geodatacubes/