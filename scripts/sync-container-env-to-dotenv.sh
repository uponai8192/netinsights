#!/usr/bin/env bash
#
# scripts/sync-container-env-to-dotenv.sh
#
# Extract a running container's app-relevant env vars to stdout in
# .env-file format. Use case: prevent the "container recreate drops env
# vars" trap that bit us during the Phase 2-vi deploy retrospective.
#
# Background: when a docker container is started with `-e FOO=bar` env
# vars (not via env_file), those values live ONLY in that container's
# memory. The moment compose / docker recreates the container — say,
# to pull a new image — those env vars are gone. Anything not in a
# committed .env or compose.yml `environment:` block evaporates.
#
# Symptoms we hit:
#   - AWS_* creds dropped → boto3 NoCredentialsError → KMS broken
#   - AWS_ENDPOINT_URL dropped → boto3 hit real AWS not LocalStack
#   - Auth0 M2M creds dropped → invite/promote scripts broken
#   - Anything not matching a too-narrow regex got silently lost
#
# This script is the recovery tool. Run BEFORE you recreate a container
# so the .env on disk captures the current truth, not whatever subset
# you remember to extract afterward.
#
# Filter: everything EXCEPT Docker-internal vars (PATH, HOSTNAME, etc.)
# and the Python virtualenv noise. We prefer over-inclusion to the
# alternative — missing one obscure var like AWS_ENDPOINT_URL costs an
# hour to diagnose.
#
# Usage:
#   ./scripts/sync-container-env-to-dotenv.sh nsmigrator-api > .env
#   sudo ./scripts/sync-container-env-to-dotenv.sh nsmigrator-api > .env
#
#   # Preview without overwriting an existing .env:
#   ./scripts/sync-container-env-to-dotenv.sh nsmigrator-api
#
#   # Append to an existing .env (de-duped on key by `sort -u`):
#   ./scripts/sync-container-env-to-dotenv.sh nsmigrator-api >> .env.tmp && \
#     awk -F= '!seen[$1]++' .env.tmp > .env && rm .env.tmp

set -euo pipefail

if [ $# -ne 1 ]; then
  echo "Usage: $0 <container-name-or-id>" >&2
  echo "" >&2
  echo "Extracts a running container's env vars to stdout in .env format," >&2
  echo "filtering out Docker- and Python-internal noise." >&2
  exit 1
fi

CONTAINER="$1"

# Verify the container exists + is running. `docker inspect` is silent on
# missing containers; the explicit check gives a clearer error.
if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
  echo "ERROR: container '$CONTAINER' not running (or doesn't exist)." >&2
  echo "       Use 'docker ps' to see what's available." >&2
  exit 2
fi

# Pull env from container, filter out Docker- and runtime-internal vars,
# sort by key. Output is .env-format (already KEY=VALUE per docker env).
docker exec "$CONTAINER" env \
  | grep -vE "^(PATH|HOSTNAME|HOME|TERM|PWD|SHLVL|_=|LANG|LC_|VIRTUAL_ENV|PYTHONPATH|PYTHONDONTWRITEBYTECODE|PYTHONUNBUFFERED|UV_|GPG_KEY|DEBIAN_FRONTEND|PYTHON_VERSION|PYTHON_SHA256)=" \
  | sort
