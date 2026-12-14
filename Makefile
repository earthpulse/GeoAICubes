COMPOSE_FILE := deploy/docker-compose.yml
COMPOSE_ENV_FILE := config/.env.example
VIEWER_DIR := apps/viewer

COMPOSE_PROJECT := geoaicubes
COMPOSE := docker compose -f $(COMPOSE_FILE) --env-file $(COMPOSE_ENV_FILE)

PORTS_DEFAULT := 8000 5173 9000 9001
CHECK_PORTS := scripts/check-ports.sh
CHECK_STACK := scripts/check-stack.sh

# Shell-export vars from config/.env.example for native dev (CLI, API, pytest).
RUN_WITH_ENV = set -a && . $(COMPOSE_ENV_FILE) && set +a

RUFF_PATHS := src tests

.PHONY: help check test api ui up up-d down check-stack

help:
	@echo "Local dev (requires: uv sync; ui also needs bun install in $(VIEWER_DIR))"
	@echo "pytest: make test (integration + unit) · e2e: make up → tests/e2e/scenarios/ui.md"
	@echo ""
	@echo "  make check       ruff (src, tests) + format + pytest"
	@echo "  make test        pytest (tests/integration, tests/unit)"
	@echo "  make api         FastAPI via uvicorn (reload; port from GEOAICUBES_API_PORT)"
	@echo "                   (stop make up first — both bind :8000)"
	@echo "  make ui          Viewer Vite dev server ($(VIEWER_DIR))"
	@echo "  make up          docker compose up --build (foreground; streams logs here)"
	@echo "  make up-d        docker compose up -d --build (background; open http://localhost:5173)"
	@echo "  make check-stack is the API reachable from the HOST, not just healthy in Docker?"
	@echo "  make down        docker compose down ($(COMPOSE_FILE))"

check:
	uv run ruff check $(RUFF_PATHS)
	uv run ruff format --check $(RUFF_PATHS)
	$(MAKE) test

test:
	$(RUN_WITH_ENV) && uv run pytest

api:
	$(RUN_WITH_ENV) && GEOAICUBES_API_RELOAD=true GEOAICUBES_API_WORKERS=1 \
		uv run python -m geoaicubes.api.main

ui:
	cd $(VIEWER_DIR) && bun run dev

up:
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
	@echo "Starting the stack in the foreground. Once the API is healthy, open:"
	@echo "  Viewer:  http://localhost:5173   (the UI calls the API from YOUR browser,"
	@echo "                                     so host :8000 must be reachable)"
	@echo "  API:     http://localhost:8000/health"
	@echo "  No Vite banner here; run 'make up-d' instead for background."
	@echo ""
	$(COMPOSE) up --build

up-d:
	@./$(CHECK_PORTS) $(COMPOSE_PROJECT) $(PORTS_DEFAULT)
	$(COMPOSE) up -d --build
	@echo ""
	@echo "Stack running in the background (no Vite banner in this terminal)."
	@echo "  Viewer:  http://localhost:5173"
	@echo "  API:     http://localhost:8000/health"
	@echo "  MinIO:   http://localhost:9001"
	@echo "  Stop:    make down"

check-stack:
	@./$(CHECK_STACK)

down:
	$(COMPOSE) down