#!/usr/bin/env bash
# Fail fast when a host port the default stack needs is already taken.
#
# Why this exists: `make compare-up` leaves the geoaicubes-optimised project on the
# same host ports as `make up` (:8000 / :5173 / :9000-9001). Compose only reports the
# clash after minio has started and the api bind fails, which reads as "ui came up,
# api did not" — the ui container is simply the previous stack's, or is left pointing
# at a dead api. Checking first turns that into one actionable line.
#
# Usage: check-ports.sh <own-compose-project> <port>...
# Exit 0 when every port is free or held by our own project.
set -uo pipefail

own_project="${1:?usage: check-ports.sh <compose-project> <port>...}"
shift

conflicts=()

for port in "$@"; do
  holder=""

  # Containers publishing the port: ours may be recreated, anyone else's blocks us.
  while IFS='|' read -r name project; do
    [ -z "${name:-}" ] && continue
    if [ "${project:-}" != "$own_project" ]; then
      holder="${name} (compose project ${project:-<none>})"
    fi
  done < <(docker ps --filter "publish=${port}" \
    --format '{{.Names}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null)

  # A native process (e.g. `make api` / `make ui`) never shows up in docker ps.
  if [ -z "$holder" ] && command -v ss >/dev/null 2>&1; then
    if [ -n "$(ss -ltnH "sport = :${port}" 2>/dev/null)" ]; then
      holder="a process outside Docker"
    fi
  fi

  [ -n "$holder" ] && conflicts+=("  :${port}  in use by ${holder}")
done

if [ ${#conflicts[@]} -gt 0 ]; then
  echo "Ports needed by this stack are busy:" >&2
  printf '%s\n' "${conflicts[@]}" >&2
  exit 1
fi
