# Running the API and viewer

[Environment setup](setup.md) · [Viewer controls](viewer.md) · [API examples](api.md)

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

See also [Optimised stores](optimisation.md).

### Storage

Runtime settings: `src/geoaicubes/config.py` — **no implicit Zarr paths**. Copy `config/.env.example` to `.env` (or export the same vars) for direct Python and CLI use. Local Compose and native Make targets use the supplied templates by default. Set `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` at minimum. Notebooks/scripts may pass an explicit path via `get_local_data_settings(path)` or `StoreAccess.filesystem(path)` without touching env.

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
