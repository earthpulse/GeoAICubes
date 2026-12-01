# GeoAICubes

ICGC GeoDataCubes and related [datacloud](https://datacloud.icgc.cat/datacloud/) assets.

## Project layout

| Path | Purpose |
|------|---------|
| `src/geoaicubes/` | Python library (shared by notebooks, API, exports, benchmarks) |
| `config/` | Env templates (`config/.env.example`, `config/.env.compose-*` for compare stacks); optional `inventory-export.json` |
| `deploy/` | Compose (`docker-compose.yml`, `docker-compose.ports-updated.yml`), Dockerfiles |
| `apps/viewer/` | Web viewer UI (talks to the API only) |
| `tests/` | `pytest` (`integration/`, `unit/`) and e2e UI catalog (`e2e/`, Cursor `/test`) |
| `data/` | Downloaded datasets (gitignored) |

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (macOS/Linux example):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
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
| Viewer | `make ui` | http://localhost:5173 |
| MinIO (optional) | `make minio-up` | S3 :9000, console :9001 |

Compose: `deploy/docker-compose.yml` with env template `config/.env.example`.

### Side-by-side compare stacks (updated vs optimised)

Run **two independent Compose projects** so you can pan/zoom the same layers in two browser tabs and compare tile latency (D1.3 / optimisation work). Each stack is API + viewer + MinIO; both bind-mount host `data/` and differ only in `GEOAICUBES_COMPOSE_LOCAL__ROOT`.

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

See also [Optimised stores](#optimised-stores-dataoptimised) and `references/zarr-optimisation-roadmap.md`.

### Storage (Step 1)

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

## STAC catalog (`catalog/`)

A **static** STAC 1.1 catalog: `catalog.json`, `collection.json`, and one Item per Zarr
store, served read-only at `GET /api/v1/stac/...`. Static, not a STAC API — so it carries
no `conformsTo` key, which is what tells STAC Browser to treat it as a catalog.

```bash
make stac-build       # or: uv run geoaicubes stac build
make stac-validate    # stac-valid against every document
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

**STAC Browser.** Point it at the catalog root:

```bash
SB_catalogUrl="http://localhost:8000/api/v1/stac/catalog.json" npm start
```

The URL must match each document's `self` link exactly, so set
`GEOAICUBES_STAC__BASE_URL` to the address a browser reaches before building — host
`localhost` vs `127.0.0.1` is enough to render an empty catalog. The catalogue maps via
the `xyz` web-map links, so the browser origin must be in `GEOAICUBES_CORS_ORIGINS`.

GeoDataCubes source: https://datacloud.icgc.cat/datacloud/geodatacubes/