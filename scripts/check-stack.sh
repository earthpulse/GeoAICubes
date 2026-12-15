#!/usr/bin/env bash
# Distinguish "the API container is healthy" from "the browser can reach it".
#
# Why this exists: `make up` streams logs where the API prints `GET /health 200 OK`
# from its own healthcheck (`127.0.0.1` *inside* the container). That reads as "the API
# is up" while the viewer fails with `ERR_CONNECTION_REFUSED` from `localhost:8000`,
# because nothing is published on the host. The two facts are about different network
# namespaces, so this checks them separately and says which one is broken.
#
# Usage: scripts/check-stack.sh [api-host-port] [ui-host-port]
set -uo pipefail

api_port="${1:-8000}"
ui_port="${2:-5173}"
env_file="${COMPOSE_ENV_FILE:-config/.env}"
if [ ! -f "$env_file" ]; then
  printf 'ERROR: %s is missing.\nCreate it: cp config/.env.example %s\n' "$env_file" "$env_file" >&2
  exit 1
fi
compose="docker compose -p geoaicubes -f deploy/docker-compose.yml --env-file ${env_file}"

fail=0

say() { printf '%s\n' "$*"; }
ok() { printf '  \033[32mOK\033[0m    %s\n' "$*"; }
bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; fail=1; }

say "Container state"
if ! docker info >/dev/null 2>&1; then
  say "  Docker is not reachable from this shell; cannot inspect containers."
  say "  (This is why 'make up' skips the port check in some environments.)"
  say ""
fi

if docker info >/dev/null 2>&1; then
  if $compose ps --status running --services 2>/dev/null | grep -qx api; then
    ok "api container running"
  else
    bad "api container not running ('make down && make up')"
  fi
  # Published host ports, as Docker itself reports them.
  published="$($compose ps --format '{{.Service}} {{.Ports}}' 2>/dev/null || true)"
  if printf '%s' "$published" | grep -Eq "(^| )0\.0\.0\.0:${api_port}->|(^| )\*:${api_port}->|:${api_port}->"; then
    ok "host :${api_port} is published by the api container"
  else
    bad "host :${api_port} is NOT published (browser requests cannot land)"
  fi
  if printf '%s' "$published" | grep -Eq ":${ui_port}->"; then
    ok "host :${ui_port} is published by the ui container"
  else
    bad "host :${ui_port} is NOT published"
  fi
fi

say ""
say "Reachability from this host (what the browser does)"

# The in-container healthcheck and the browser hit different addresses.
if curl -fsS -m 3 "http://127.0.0.1:${api_port}/health" >/dev/null 2>&1; then
  ok "http://127.0.0.1:${api_port}/health answers"
else
  bad "http://127.0.0.1:${api_port}/health refused"
fi

# localhost may resolve to ::1, where a 127.0.0.1-only bind is invisible. That single
# mismatch is a classic 'ERR_CONNECTION_REFUSED' cause on dual-stack hosts.
if getent ahosts localhost 2>/dev/null | grep -q '^::1'; then
  if curl -fsS -m 3 "http://[::1]:${api_port}/health" >/dev/null 2>&1; then
    ok "http://[::1]:${api_port}/health answers (IPv6 path)"
  else
    bad "http://[::1]:${api_port}/health refused while 127.0.0.1 works"
    say "        -> the browser is resolving 'localhost' to IPv6. Either publish on"
    say "           the host's default bind (compose does) or use 127.0.0.1 in"
    say "           VITE_API_BASE_URL."
  fi
fi

if curl -fsS -m 3 "http://localhost:${api_port}/health" >/dev/null 2>&1; then
  ok "http://localhost:${api_port}/health answers"
else
  bad "http://localhost:${api_port}/health refused"
fi

if curl -fsS -m 3 "http://localhost:${ui_port}/" >/dev/null 2>&1; then
  ok "http://localhost:${ui_port}/ answers"
else
  bad "http://localhost:${ui_port}/ refused (viewer not served)"
fi

say ""
if curl -fsS -m 3 "http://localhost:${api_port}/health/cache" 2>/dev/null | head -c 200; then
  say ""
  say "  ^ tile cache counters (hits stay at 0 until the browser tiles)"
fi

say ""
if [ "$fail" -ne 0 ]; then
  say "Some checks failed. A healthy container does NOT imply a reachable port."
  exit 1
fi
say "All checks passed."
