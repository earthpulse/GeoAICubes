# Running the API and viewer

[Environment setup](setup.md) · [Viewer controls](viewer.md) · [API examples](api.md)

## Local stack

Requires `config/.env` — see [setup](setup.md) (`cp config/.env.example config/.env`).

```bash
make help
make api          # FastAPI on :8000
make ui           # Vite viewer on :5173 (bun install in apps/viewer first)
make up-d         # local: API + UI + MinIO in Docker
make up-cloud-d   # cloud: API + UI, S3 discovery (no MinIO)
make down         # stop local stack
make down-cloud   # stop cloud stack
```

| Service | Command | URL |
|---------|---------|-----|
| API | `make api` | http://localhost:8000/health · OpenAPI http://localhost:8000/docs |
| Inventory | (API up) | `GET /api/v1/inventory/zarr` |
| Tiles | (API up) | `/tiles/zarr/tiles/WebMercatorQuad/{z}/{x}/{y}.png?...` |
| Change tiles | (API up) | `/tiles/change/WebMercatorQuad/{z}/{x}/{y}.png?a_url=…&b_url=…` |
| Viewer | `make ui` | http://localhost:5173 |

Compose: `deploy/docker-compose.yml` (local) and `deploy/docker-compose.cloud.yml` (overlay), both with **`config/.env`**. Remote buckets use `make up-cloud-d` after setting `GEOAICUBES_DISCOVERY_MODE=s3` and the `GEOAICUBES_S3__*` variables in `config/.env`.

### Inventory cache

`GET /api/v1/inventory/zarr` opens every store to read its metadata, and the viewer calls it on **every page reload**:

| Backend | Cold | Cached |
|---|---:|---:|
| filesystem | 244 ms | **2.9 ms** |
| S3 / OVH | ~7 500 ms | **~3 ms** |

A plain TTL would break "pick up new data", so the cache is **validated**, not merely expired:

1. Store discovery always runs (one `iterdir` / LIST).
2. If the set of store ids changed → rebuild.
3. Otherwise compare a version token per store: `mtime`+size of `zarr.json` locally, or S3 `ETag`+size. Both change when `optimise` re-consolidates metadata, which it writes last.
4. Only a changed token rebuilds.

Verified cases (TTL forced to 0 so validation runs every call):

| Scenario | Behaviour |
|---|---|
| unchanged | 1 ms, no rebuild |
| `zarr.json` touched | rebuild |
| store added | rebuild, new store visible |
| store removed | rebuild |

`GEOAICUBES_INVENTORY_CACHE__TTL_S` (default 30) bounds how often validation runs at all, so a burst of reloads is free. `?refresh=true` forces a rebuild. A frozen inventory snapshot for deliverables is written to `config/inventory-export.json` when you export via the CLI.

**With multiple workers** the memory cache is per process, so without help each worker rebuilds once — measured against 4 workers: `254, 8, 7, 7, 253, 243, 9, 7 ms`. The built inventory is therefore also written to a small JSON file (`GEOAICUBES_INVENTORY_CACHE__DIR`, default `<tmp>/geoaicubes`), which a cold worker reads and **validates with the same token** before using. Same run afterwards: `255, 10, 7, 8, 22, 26, 9, 8 ms` — no 250 ms spikes. The disk copy can only save work; it cannot serve data that no longer matches the stores.

The per-store detail endpoint (`/inventory/zarr/{id}`) is served from the warm entry. It used to reopen the store with `probe_reads=True` on every call, which the viewer did once per store at startup.

### API workers

Tile rendering is CPU-bound (130–240 ms per 512 px tile) and a fitted viewport needs 15–40 tiles, so one worker serialises the first paint. Measured, 15-tile cold viewport, 6 parallel connections (48-core host):

| Workers | Cold viewport | Steady median |
|---:|---:|---:|
| 1 | 3208 ms | 3184 ms |
| 4 | 1813 ms | 1357 ms |
| **8** | 680–1465 ms | **920–954 ms** |
| 16 | 1090–1148 ms | 726–1319 ms |

**The curve flattens at 8 and 16 is no better.** Beyond 8 the wall clock is limited by request concurrency rather than core count. Reproduce on the deployment hardware — core count changes where it saturates.

`GEOAICUBES_API_WORKERS` ships as **8** in `config/.env.example` and Compose. The *code* default is 1: an unconfigured `geoaicubes.api.main` (a test, a script) serves a single process rather than forking eight. Two constraints, both enforced rather than left to fail silently:

- **Uvicorn ignores `--workers` when `--reload` is on.** `geoaicubes.api.main` raises instead of appearing to honour the setting, which is why Compose runs `python -m geoaicubes.api.main` rather than the `uvicorn` CLI.
- **The tile cache is per process.** Memory is `workers × GEOAICUBES_TILE_CACHE__MB` = 8 × 512 MiB ≈ **4 GiB**, and each worker warms independently. On a 2-vCPU demo VM, 2–4 workers captures most of the gain for a quarter of the memory.

`make api` uses reload with a single worker for local development.

### Viewer says "API unreachable" but the API logs look healthy

These are two different network namespaces, and the logs cannot tell them apart:

| What you see | Where it came from |
|---|---|
| `GET /health 200 OK` from `127.0.0.1:xxxxx` | the **container's own healthcheck** |
| `GET /tiles/... 200 OK` from `172.23.0.1:xxxxx` | the **host gateway** = a real browser |

So a stream of `200 OK` proves the app works *inside* the container, nothing more. The viewer calls the API from **your browser**, so host `:8000` must be published. Run:

```bash
make check-stack        # container state AND host reachability, separately
```

Common causes, in order:

1. **Port not published** — `docker compose ps` shows `8000/tcp` without a `->`. A stale container from an interrupted `make up` (Ctrl-C) is the usual reason; `make down` first.
2. **IPv6 vs IPv4** — `localhost` resolving to `::1` while nothing listens there. The browser reports this identically to a closed port. `make check-stack` tests both and says which failed; `VITE_API_BASE_URL=http://127.0.0.1:8000` sidesteps it.
3. **A native `make api`/`make ui` already holds the port**, so the container fails to bind. `make check-stack` reports the conflict.

`ERR_CONNECTION_REFUSED` is always TCP-level: no process accepted the connection. It is never CORS (that appears as a CORS error with a response) and never the tile cache.

The viewer shows the failing URL and aborts after 15 s instead of hanging on "Health…" indefinitely.

### Storage

Runtime settings: `src/geoaicubes/config.py` — **no implicit Zarr paths**. Create **`config/.env`** from `config/.env.example` (see [setup](setup.md)); Make and Compose always use that file. Set `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` at minimum. Notebooks/scripts may pass an explicit path via `get_local_data_settings(path)` or `StoreAccess.filesystem(path)` without touching env.

| Mode | `GEOAICUBES_DISCOVERY_MODE` | Zarr root |
|------|-----------------------------|-----------|
| Native dev | `filesystem` (default) | `GEOAICUBES_LOCAL__ROOT` (required) |
| S3 / MinIO | `s3` | `s3://{bucket}/{prefix}/{store}.zarr/` (`GEOAICUBES_S3__*`; prefix required) |

MinIO in Compose bind-mounts host `data/` in-place. The API container uses `GEOAICUBES_COMPOSE_LOCAL__ROOT` from the env file (default `/data/optimised`).

For side-by-side comparison of `data/updated` vs `data/optimised`, see [Optimised stores](optimisation.md) and the performance report; the viewer difference is pyramid layout, not a second documented stack recipe.

### Logging

`GEOAICUBES_LOG_LEVEL` (default `INFO`) — shared format via `geoaicubes.logging_config` for CLI and API.