COMPOSE_FILE := deploy/docker-compose.yml
COMPOSE_ENV_FILE := config/.env.example

VIEWER_DIR := apps/viewer

COMPOSE := docker compose -f $(COMPOSE_FILE) --env-file $(COMPOSE_ENV_FILE)

# Shell-export vars from config/.env.example for native dev (CLI, API, pytest).
RUN_WITH_ENV = set -a && . $(COMPOSE_ENV_FILE) && set +a

RUFF_PATHS := src tests

.PHONY: help check check-notebooks test api ui build up up-d down logs minio-up minio-down inventory-export perf-env perf-manifest perf-baseline-local perf-baseline-s3 perf-baseline-full perf-compare perf-viz perf-ai perf-ndvi perf-viz-s3 perf-ai-s3 perf-ndvi-s3

INVENTORY_EXPORT := config/inventory-export.json

help:
	@echo "Local dev (requires: uv sync; ui also needs bun install in $(VIEWER_DIR))"
	@echo "pytest: make test (integration + unit) · e2e: make up → Cursor /test"
	@echo ""
	@echo "  make check             ruff (src, tests) + format + pytest"
	@echo "  make check-notebooks   optional ruff on notebooks/"
	@echo "  make test              pytest (tests/integration, tests/unit)"
	@echo "  make api               FastAPI via uvicorn (reload; port from GEOAICUBES_API_PORT)"
	@echo "  make ui                Viewer Vite dev server ($(VIEWER_DIR))"
	@echo "  make build             Rebuild api/ui images (after Dockerfile or dep changes)"
	@echo "  make up                docker compose up --build (foreground; streams logs here)"
	@echo "  make up-d              docker compose up -d (background; open http://localhost:5173)"
	@echo "  make logs              follow api + ui container logs (after up-d)"
	@echo "  make minio-up          MinIO only (:9000 / :9001) for native API/UI dev"
	@echo "  make minio-down        Stop MinIO container"
	@echo "  make inventory-export  Snapshot GET /api/v1/inventory/zarr → $(INVENTORY_EXPORT)"
	@echo "  make down              docker compose down ($(COMPOSE_FILE))"

check:
	uv run ruff check $(RUFF_PATHS)
	uv run ruff format --check $(RUFF_PATHS)
	$(MAKE) test

check-notebooks:
	uv run ruff check notebooks

test:
	$(RUN_WITH_ENV) && uv run pytest

api:
	$(RUN_WITH_ENV) && GEOAICUBES_API_RELOAD=true uv run python -m geoaicubes.api.main

ui:
	cd $(VIEWER_DIR) && bun run dev

build:
	$(COMPOSE) build

up:
	$(COMPOSE) up

up-d:
	$(COMPOSE) up -d --build
	@echo ""
	@echo "Stack running in the background (no Vite banner in this terminal)."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo "  MinIO:   http://localhost:9001"
	@echo "  Logs:    make logs"
	@echo "  Stop:    make down"

logs:
	$(COMPOSE) logs -f ui api

minio-up:
	$(COMPOSE) up -d minio
	@echo "MinIO S3: http://localhost:9000  console: http://localhost:9001"
	@echo "In-place data dir: repo data/ (create buckets from console or mc if you need S3 clients)"

minio-down:
	$(COMPOSE) stop minio

down:
	$(COMPOSE) down

inventory-export:
	$(RUN_WITH_ENV) && uv run geoaicubes inventory-export --output $(INVENTORY_EXPORT)

# D1.3 baseline (see references/geodatacubes-performance-review.md, I0-I3).
# Runs land in runs/ (gitignored); reader axis is never averaged across.
perf-env:
	$(RUN_WITH_ENV) && uv run geoaicubes perf env

perf-manifest:
	$(RUN_WITH_ENV) && uv run geoaicubes perf manifest

perf-baseline-local:
	$(RUN_WITH_ENV) && uv run geoaicubes perf baseline --backend local \
		--preset quick --out runs/baseline-local

perf-baseline-s3:
	@test -f config/.env || { echo "config/.env missing (needs GEOAICUBES_S3__* credentials)"; exit 1; }
	set -a && . config/.env && set +a && uv run geoaicubes perf baseline --backend s3 \
		--preset quick --out runs/baseline-s3

perf-baseline-full:
	$(RUN_WITH_ENV) && uv run geoaicubes perf baseline --backend local \
		--preset full --out runs/baseline-local-full

# Named workloads: outputs go to runs/baseline-<workload>-<backend>/
perf-viz:
	$(RUN_WITH_ENV) && uv run geoaicubes perf baseline --backend local --workload viz

perf-ai:
	$(RUN_WITH_ENV) && uv run geoaicubes perf baseline --backend local --workload ai

perf-ndvi:
	$(RUN_WITH_ENV) && uv run geoaicubes perf baseline --backend local --workload ndvi

perf-viz-s3:
	@test -f config/.env || { echo "config/.env missing (needs GEOAICUBES_S3__* credentials)"; exit 1; }
	set -a && . config/.env && set +a && uv run geoaicubes perf baseline --backend s3 --workload viz

perf-ai-s3:
	@test -f config/.env || { echo "config/.env missing (needs GEOAICUBES_S3__* credentials)"; exit 1; }
	set -a && . config/.env && set +a && uv run geoaicubes perf baseline --backend s3 --workload ai

perf-ndvi-s3:
	@test -f config/.env || { echo "config/.env missing (needs GEOAICUBES_S3__* credentials)"; exit 1; }
	set -a && . config/.env && set +a && uv run geoaicubes perf baseline --backend s3 --workload ndvi

perf-compare:
	$(RUN_WITH_ENV) && uv run geoaicubes perf compare runs/baseline-local runs/baseline-s3