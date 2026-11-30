# GeoAICubes

ICGC GeoDataCubes and related [datacloud](https://datacloud.icgc.cat/datacloud/) assets.

## Project layout

| Path | Purpose |
|------|---------|
| `src/geoaicubes/` | Python library (shared by notebooks, API, exports, benchmarks) |
| `config/` | Env template (`config/.env.example`); optional `inventory-export.json` snapshot |
| `deploy/` | Docker Compose and deployment assets |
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

### Storage (Step 1)

Runtime settings: `src/geoaicubes/config.py` — **no implicit Zarr paths**. Copy `config/.env.example` to `.env` (or export the same vars) before CLI, API, Compose, or `make test`. Set `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` at minimum. Notebooks/scripts may pass an explicit path via `get_local_data_settings(path)` or `StoreAccess.filesystem(path)` without touching env.

| Mode | `GEOAICUBES_DISCOVERY_MODE` | Zarr root |
|------|-----------------------------|-----------|
| Native dev | `filesystem` (default) | `GEOAICUBES_LOCAL__ROOT` (required) |
| S3 / MinIO | `s3` | `s3://{bucket}/{prefix}/{store}.zarr/` (`GEOAICUBES_S3__*`; prefix required) |

MinIO in Compose bind-mounts host `data/` in-place. The API container uses `GEOAICUBES_COMPOSE_LOCAL__ROOT` from the env file (e.g. `/data/updated`).

### Logging

`GEOAICUBES_LOG_LEVEL` (default `INFO`) — shared format via `geoaicubes.logging_config` for CLI and API.

### Inventory snapshot

```bash
make inventory-export   # writes config/inventory-export.json (API must be up for live fetch)
```

GeoDataCubes source: https://datacloud.icgc.cat/datacloud/geodatacubes/