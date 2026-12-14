#!/usr/bin/env bash
# Preflight before starting the cloud compose overlay: verify config/.env points at a remote bucket.
#
# Why a separate script: the check has to read and validate five variables, and doing
# that inline in a Makefile recipe means fighting `$$` escaping (a first attempt
# produced a PID where a variable name was expected). A script is also runnable on its
# own, which is what makes it testable at all.
#
# Exit 0 with a one-line summary on success; exit 1 with an actionable message otherwise.
set -uo pipefail

env_file="${1:-config/.env}"

if [ ! -f "$env_file" ]; then
  cat >&2 <<EOF
Missing $env_file.

It holds the S3 credentials and is gitignored on purpose. Create it with:

  cp config/.env.example $env_file

then fill in the GEOAICUBES_S3__* block (endpoint, bucket, prefix, access key,
secret). The defaults in .env.example are MinIO dev values and will not work.
EOF
  exit 1
fi

# shellcheck disable=SC1090
set -a
. "./$env_file"
set +a

required=(
  GEOAICUBES_S3__ENDPOINT_URL
  GEOAICUBES_S3__BUCKET
  GEOAICUBES_S3__PREFIX
  GEOAICUBES_S3__ACCESS_KEY_ID
  GEOAICUBES_S3__SECRET_ACCESS_KEY
)

missing=()
for key in "${required[@]}"; do
  value="${!key:-}"
  # `dev-only` is the MinIO placeholder. Treating it as missing is the point of this
  # script: the base compose file would otherwise happily start a "cloud" stack that
  # authenticates against a bucket with the wrong credentials.
  if [ -z "$value" ] || [[ "$value" == *dev-only* ]]; then
    missing+=("$key")
  fi
done

if [ ${#missing[@]} -gt 0 ]; then
  {
    echo "$env_file is missing a usable value for:"
    printf '  %s\n' "${missing[@]}"
    echo ""
    echo "Still MinIO dev defaults? The cloud overlay reads a remote bucket and"
    echo "cannot use the geoaicubes/geoaicubes-dev-only placeholders."
  } >&2
  exit 1
fi

endpoint="${GEOAICUBES_S3__ENDPOINT_URL}"
case "$endpoint" in
  http://minio*|http://localhost*|http://127.0.0.1*)
    {
      echo "$env_file points GEOAICUBES_S3__ENDPOINT_URL at '$endpoint'."
      echo "That is the local MinIO container. For the cloud overlay it must be the"
      echo "remote endpoint, e.g. https://s3.gra.perf.cloud.ovh.net"
    } >&2
    exit 1
    ;;
esac

echo
if [ "${GEOAICUBES_S3__PREFIX}" = "updated" ]; then
  cat >&2 <<'EOF'
Note: GEOAICUBES_S3__PREFIX=updated.

That tree has no overview pyramids, so every tile reprojects full resolution over the
network even at low zoom. Measured on s3.gra.perf.cloud.ovh.net, one z13 orto tile:

    updated    ~56 000 ms   (level: none, base 0.25 m)
    optimised  ~1 400 ms    (level: overviews/L64)

For a browsable viewer point the prefix at the optimised tree instead. `updated` is
the baseline, not a browsing target. Continuing anyway.
EOF
fi

echo "Cloud target: s3://${GEOAICUBES_S3__BUCKET}/${GEOAICUBES_S3__PREFIX}" \
  "via ${endpoint} (region ${GEOAICUBES_S3__REGION:-unset})"
