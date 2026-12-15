COMPOSE_FILE := deploy/docker-compose.yml
COMPOSE_CLOUD_FILE := deploy/docker-compose.cloud.yml
COMPOSE_ENV_FILE := config/.env
VIEWER_DIR := apps/viewer

COMPOSE_PROJECT := geoaicubes
COMPOSE_CLOUD_PROJECT := geoaicubes-cloud
COMPOSE := docker compose -p $(COMPOSE_PROJECT) -f $(COMPOSE_FILE) --env-file $(COMPOSE_ENV_FILE)
COMPOSE_CLOUD := docker compose -p $(COMPOSE_CLOUD_PROJECT) -f $(COMPOSE_FILE) -f $(COMPOSE_CLOUD_FILE) --env-file $(COMPOSE_ENV_FILE)

PORTS_DEFAULT := 8000 5173 9000 9001
PORTS_CLOUD := 8000 5173
CHECK_PORTS := scripts/check-ports.sh
CHECK_STACK := scripts/check-stack.sh

# Shell-export vars from config/.env for native dev (CLI, API, pytest).
RUN_WITH_ENV = set -a && . $(COMPOSE_ENV_FILE) && set +a

RUFF_PATHS := src tests

.PHONY: help require-env check test api ui up up-d down up-cloud up-cloud-d down-cloud check-stack

require-env:
	@test -f $(COMPOSE_ENV_FILE) || { \
		echo "ERROR: $(COMPOSE_ENV_FILE) is missing." >&2; \
		echo "Create it: cp config/.env.example $(COMPOSE_ENV_FILE)" >&2; \
		exit 1; \
	}

help:
	@echo "Local dev (requires: uv sync; ui also needs bun install in $(VIEWER_DIR))"
	@echo "Env: $(COMPOSE_ENV_FILE) required — cp config/.env.example $(COMPOSE_ENV_FILE)"
	@echo "pytest: make test (integration + unit) · e2e: make up → tests/e2e/scenarios/ui.md"
	@echo ""
	@echo "  make check       ruff (src, tests) + format + pytest"
	@echo "  make test        pytest (tests/integration, tests/unit)"
	@echo "  make api         FastAPI via uvicorn (reload; port from GEOAICUBES_API_PORT)"
	@echo "                   (stop make up first — both bind :8000)"
	@echo "  make ui          Viewer Vite dev server ($(VIEWER_DIR))"
	@echo "  make up          local stack: compose up --build (foreground)"
	@echo "  make up-d        local stack: compose up -d --build (MinIO + data/ mount)"
	@echo "  make down        docker compose down (local project $(COMPOSE_PROJECT))"
	@echo "  make up-cloud    cloud stack: S3 discovery, no MinIO (foreground)"
	@echo "  make up-cloud-d  cloud stack: background (:8000 / :5173; s3 vars in $(COMPOSE_ENV_FILE))"
	@echo "  make down-cloud  docker compose down (cloud project $(COMPOSE_CLOUD_PROJECT))"
	@echo "  make check-stack is the API reachable from the HOST, not just healthy in Docker?"

check: require-env
	uv run ruff check $(RUFF_PATHS)
	uv run ruff format --check $(RUFF_PATHS)
	$(MAKE) test

test: require-env
	$(RUN_WITH_ENV) && uv run pytest

api: require-env
	$(RUN_WITH_ENV) && GEOAICUBES_API_RELOAD=true GEOAICUBES_API_WORKERS=1 \
		uv run python -m geoaicubes.api.main

ui:
	cd $(VIEWER_DIR) && bun run dev

up: require-env
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
	@echo "Starting the local stack in the foreground. Once the API is healthy, open:"
	@echo "  Viewer:  http://localhost:5173   (the UI calls the API from YOUR browser,"
	@echo "                                     so host :8000 must be reachable)"
	@echo "  API:     http://localhost:8000/health"
	@echo "  No Vite banner here; run 'make up-d' instead for background."
	@echo ""
	$(COMPOSE) up --build

up-d: require-env
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
	$(COMPOSE) up -d --build
	@echo ""
	@echo "Local stack running in the background (no Vite banner in this terminal)."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo "  MinIO:   http://localhost:9001"
	@echo "  Stop:    make down"

up-cloud: require-env
	@./$(CHECK_PORTS) $(COMPOSE_CLOUD_PROJECT) $(PORTS_CLOUD)
	@echo "Starting the cloud stack (S3 / OVH). Ensure $(COMPOSE_ENV_FILE) has GEOAICUBES_DISCOVERY_MODE=s3."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo ""
	$(COMPOSE_CLOUD) up --build

up-cloud-d: require-env
	@./$(CHECK_PORTS) $(COMPOSE_CLOUD_PROJECT) $(PORTS_CLOUD)
	$(COMPOSE_CLOUD) up -d --build
	@echo ""
	@echo "Cloud stack running in the background (project $(COMPOSE_CLOUD_PROJECT))."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo "  Stop:    make down-cloud"

check-stack: require-env
	@COMPOSE_ENV_FILE=$(COMPOSE_ENV_FILE) ./$(CHECK_STACK)

down: require-env
	$(COMPOSE) down

down-cloud: require-env
	$(COMPOSE_CLOUD) down