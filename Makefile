COMPOSE_FILE := deploy/docker-compose.yml
COMPOSE_ENV_FILE := config/.env.example
COMPOSE_ENV_UPDATED := config/.env.compose-updated
COMPOSE_ENV_OPTIMISED := config/.env.compose-optimised
COMPOSE_PORTS_UPDATED := deploy/docker-compose.ports-updated.yml
COMPOSE_PROJECT_UPDATED := geoaicubes-updated
COMPOSE_PROJECT_OPTIMISED := geoaicubes-optimised
# Remote-bucket overlay (S3/OVH) and the secret-bearing env file it needs.
COMPOSE_CLOUD_OVERLAY := deploy/docker-compose.cloud.yml
COMPOSE_ENV_SECRETS := config/.env
COMPOSE_PROJECT_CLOUD := geoaicubes-cloud

VIEWER_DIR := apps/viewer

COMPOSE_PROJECT := geoaicubes

COMPOSE := docker compose -f $(COMPOSE_FILE) --env-file $(COMPOSE_ENV_FILE)
COMPOSE_OPTIMISED := docker compose -f $(COMPOSE_FILE) --env-file $(COMPOSE_ENV_OPTIMISED) -p $(COMPOSE_PROJECT_OPTIMISED)
COMPOSE_UPDATED := docker compose -f $(COMPOSE_FILE) -f $(COMPOSE_PORTS_UPDATED) --env-file $(COMPOSE_ENV_UPDATED) -p $(COMPOSE_PROJECT_UPDATED)
# Cloud stack: base + S3 overlay, credentials from config/.env (gitignored).
#
# `--env-file` only feeds Compose interpolation ($X in the YAML); it must come *after*
# the -f files for readability but its position does not matter to Compose. The
# separate project name keeps cloud and local stacks from replacing each other's
# containers when they reuse the same ports.
COMPOSE_CLOUD := docker compose -f $(COMPOSE_FILE) -f $(COMPOSE_CLOUD_OVERLAY) --env-file $(COMPOSE_ENV_SECRETS) -p $(COMPOSE_PROJECT_CLOUD)
# `down` must work with no env file, and cannot: the overlay's ${X:?} guards abort
# interpolation, so even a teardown fails. The cloud project's containers are named
# geoaicubes-cloud-*, so removing them by project name works without the overlay and
# without credentials.
COMPOSE_CLOUD_DOWN := docker compose -p $(COMPOSE_PROJECT_CLOUD)

# Host ports each stack publishes (see deploy/docker-compose*.yml). Checked before
# starting so a clash fails in one line instead of leaving a half-built stack.
PORTS_DEFAULT := 8000 5173 9000 9001
PORTS_UPDATED := 8001 5174 9010 9011
CHECK_PORTS := scripts/check-ports.sh
CHECK_STACK := scripts/check-stack.sh
CHECK_CLOUD_ENV := scripts/check-cloud-env.sh

# Shell-export vars from config/.env.example for native dev (CLI, API, pytest).
RUN_WITH_ENV = set -a && . $(COMPOSE_ENV_FILE) && set +a

RUFF_PATHS := src tests

.PHONY: help check check-notebooks test api api-workers ui build up up-d down logs minio-up minio-down compare-up compare-down compare-logs-updated compare-logs-optimised inventory-export stac-build stac-inspect stac-validate stac-validate-api perf-env perf-manifest perf-baseline-local perf-baseline-s3 perf-baseline-full perf-compare perf-viz perf-ai perf-ndvi perf-viz-s3 perf-ai-s3 perf-ndvi-s3 check-stack cloud-up cloud-up-d cloud-down cloud-logs

INVENTORY_EXPORT := config/inventory-export.json

help:
	@echo "Local dev (requires: uv sync; ui also needs bun install in $(VIEWER_DIR))"
	@echo "pytest: make test (integration + unit) · e2e: make up → Cursor /test"
	@echo ""
	@echo "  make check             ruff (src, tests) + format + pytest"
	@echo "  make check-notebooks   optional ruff on notebooks/"
	@echo "  make test              pytest (tests/integration, tests/unit)"
	@echo "  make api               FastAPI via uvicorn (reload; port from GEOAICUBES_API_PORT)"
	@echo "                         (stop make up first — both bind :8000)"
	@echo "  make api-workers       multi-worker API (WORKERS=8 make api-workers; no reload)"
	@echo "  make ui                Viewer Vite dev server ($(VIEWER_DIR))"
	@echo "  make build             Rebuild api/ui images (after Dockerfile or dep changes)"
	@echo "  make up                docker compose up --build (foreground; streams logs here)"
	@echo "  make up-d              docker compose up -d (background; open http://localhost:5173)"
	@echo "  make logs              follow api + ui container logs (after up-d)"
	@echo "  make check-stack       is the API reachable from the HOST, not just healthy in Docker?"
	@echo "  make minio-up          MinIO only (:9000 / :9001) for native API/UI dev"
	@echo "  make minio-down        Stop MinIO container"
	@echo "  make inventory-export  Snapshot GET /api/v1/inventory/zarr → $(INVENTORY_EXPORT)"
	@echo "  make stac-build        Build the static STAC catalog under catalog/"
	@echo "  make stac-inspect      STORE=data/... print what a store yields (no writes)"
	@echo "  make stac-validate     Validate catalog/ with stac-valid"
	@echo "  make stac-validate-api Validate the running STAC API (Core + Collections)"
	@echo "  make down              docker compose down ($(COMPOSE_FILE))"
	@echo "  make cloud-up          same stack, but stores read from the S3/OVH bucket (config/.env)"
	@echo "  make cloud-up-d        as above, background"
	@echo "  make cloud-down        stop the cloud stack"
	@echo "  make cloud-logs        follow api+ui of the cloud stack"
	@echo "  make compare-up        two stacks: optimised (:5173) vs updated (:5174)"
	@echo "  make compare-down      stop both compare stacks"
	@echo "  make compare-logs-*    follow api+ui (updated or optimised stack)"

check:
	uv run ruff check $(RUFF_PATHS)
	uv run ruff format --check $(RUFF_PATHS)
	$(MAKE) test

check-notebooks:
	uv run ruff check notebooks

test:
	$(RUN_WITH_ENV) && uv run pytest

api:
	$(RUN_WITH_ENV) && GEOAICUBES_API_RELOAD=true GEOAICUBES_API_WORKERS=1 \
		uv run python -m geoaicubes.api.main

# Multi-worker server for measuring first-paint latency. Reload is incompatible.
api-workers:
	$(RUN_WITH_ENV) && GEOAICUBES_API_RELOAD=false \
		GEOAICUBES_API_WORKERS=$${WORKERS:-8} uv run python -m geoaicubes.api.main

ui:
	cd $(VIEWER_DIR) && bun run dev

build:
	$(COMPOSE) build

up:
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
	@echo "Starting the stack in the foreground. Once the API is healthy, open:"
	@echo "  Viewer:  http://localhost:5173   (the UI calls the API from YOUR browser,"
	@echo "                                     so host :8000 must be reachable)"
	@echo "  API:     http://localhost:8000/health"
	@echo "  No Vite banner here; run 'make up-d' instead for background + log tail."
	@echo ""
	$(COMPOSE) up

up-d:
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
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

# Separates "container healthy" from "browser can reach it". Those are different
# network namespaces: the API logs its own healthcheck as 127.0.0.1, which looks
# healthy while localhost:8000 refuses the browser's connection.
check-stack:
	@./$(CHECK_STACK)

minio-up:
	$(COMPOSE) up -d minio
	@echo "MinIO S3: http://localhost:9000  console: http://localhost:9001"
	@echo "In-place data dir: repo data/ (create buckets from console or mc if you need S3 clients)"

minio-down:
	$(COMPOSE) stop minio

down:
	$(COMPOSE) down

# --- cloud stack (S3/OVH) -------------------------------------------------------
# Same API + viewer as `make up`, but the API discovers and tiles stores from the
# configured bucket instead of data/. Credentials come from config/.env.
#
# Preflight exists because the failure modes here are silent rather than loud:
#   * no credentials  -> Compose's ${X:?} guard, but only if the var is truly unset
#   * same ports      -> Compose replaces the local api container, and the "cloud"
#                        stack then serves local tiles; --project-name prevents the
#                        replacement but the port clash still has to be caught
cloud-up:
	@./$(CHECK_CLOUD_ENV)
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT_CLOUD) 8000 5173
	@echo "Starting the CLOUD stack in the foreground. Once the API is healthy, open:"
	@echo "  Viewer:  http://localhost:5173   (tiles are read from the bucket, not data/)"
	@echo "  Verify:  make check-stack   then  curl localhost:8000/api/v1/inventory/zarr"
	@echo "  Stop:    make cloud-down"
	@echo ""
	$(COMPOSE_CLOUD) up

cloud-up-d:
	@./$(CHECK_CLOUD_ENV)
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT_CLOUD) 8000 5173
	$(COMPOSE_CLOUD) up -d --build
	@echo ""
	@echo "Cloud stack running in the background (reading the remote bucket)."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo "  Logs:    make cloud-logs"
	@echo "  Stop:    make cloud-down"

cloud-logs:
	$(COMPOSE_CLOUD) logs -f ui api

# Deliberately no compose files and no --env-file: `down` must work even if config/.env
# was deleted or its credentials were rotated. Any compose call on this project that
# includes the overlay aborts on the ${X:?} guards, which would leave containers
# orphaned at exactly the moment someone needs to clean up. Containers are named
# geoaicubes-cloud-*, so the project name is enough; --remove-orphans clears the rest.
cloud-down:
	$(COMPOSE_CLOUD_DOWN) down --remove-orphans

compare-up:
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT_OPTIMISED) $(PORTS_DEFAULT)
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT_UPDATED) $(PORTS_UPDATED)
	$(COMPOSE_OPTIMISED) up -d --build
	$(COMPOSE_UPDATED) up -d --build
	@echo ""
	@echo "Compare stacks (side-by-side viewers)."
	@echo "  Optimised: http://localhost:5173  API http://localhost:8000/health  MinIO :9001"
	@echo "  Updated:   http://localhost:5174  API http://localhost:8001/health  MinIO :9011"
	@echo "  Logs:      make compare-logs-optimised  (or compare-logs-updated)"
	@echo "  Stop:      make compare-down"

compare-down:
	$(COMPOSE_OPTIMISED) down
	$(COMPOSE_UPDATED) down

compare-logs-updated:
	$(COMPOSE_UPDATED) logs -f ui api

compare-logs-optimised:
	$(COMPOSE_OPTIMISED) logs -f ui api

inventory-export:
	$(RUN_WITH_ENV) && uv run geoaicubes inventory-export --output $(INVENTORY_EXPORT)

# Static STAC catalog (D3.1). Build after `geoaicubes optimise` so the Items reflect
# the served stores; `stac inspect` shows what a store yields before writing anything.
stac-build:
	$(RUN_WITH_ENV) && uv run geoaicubes stac build

stac-inspect:
	$(RUN_WITH_ENV) && uv run geoaicubes stac inspect $(STORE)

stac-validate:
	$(RUN_WITH_ENV) && uv run --with stac-valid --with rpds-py geoaicubes stac validate

# STAC API conformance (Core + Collections) against a running API. Requires `make api`.
# Uses the reference validator from radiantearth, not our own assertions.
STAC_API_URL ?= http://localhost:8000/api/v1/stac
stac-validate-api:
	uv run --with stac-api-validator --with rpds-py stac-api-validator \
		--root-url $(STAC_API_URL) --conformance core --conformance collections \
		--collection geoaicubes-demo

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