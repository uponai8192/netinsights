#!/usr/bin/env bash
# deploy-sandbox.sh — build the API image locally, push to GHCR, then SSH the
# sandbox server to pull and restart.  Mirrors what the CD Actions workflow does
# so you can deploy any local branch without merging to main.
#
# Required env vars:
#   SANDBOX_HOST      IP or hostname of the target server
#   GHCR_TOKEN        GitHub PAT with write:packages + read:packages scope
#   GHCR_USER         GitHub username or org (default: uponai8192)
#
# Optional env vars:
#   SANDBOX_USER      SSH user on the target server          (default: root)
#   SANDBOX_KEY       Path to the SSH private key file       (default: ~/.ssh/id_rsa)
#   SANDBOX_DIR       Remote directory for the stack         (default: /opt/nsmigrator)
#   IMAGE_TAG         Tag to push/pull                       (default: dev-local)
#
# Usage:
#   SANDBOX_HOST=1.2.3.4 GHCR_TOKEN=ghp_xxx SANDBOX_KEY=~/.ssh/mykey ./scripts/deploy-sandbox.sh
#
# One-time GHCR token setup:
#   github.com → Settings → Developer settings → Personal access tokens
#   → Generate new token (classic) → scopes: write:packages, read:packages, repo
#   Store in your shell profile: export GHCR_TOKEN=ghp_xxx

set -euo pipefail

# ── config ────────────────────────────────────────────────────────────────────

SANDBOX_HOST="${SANDBOX_HOST:-}"
GHCR_TOKEN="${GHCR_TOKEN:-}"
GHCR_USER="${GHCR_USER:-uponai8192}"
SANDBOX_USER="${SANDBOX_USER:-root}"
SANDBOX_KEY="${SANDBOX_KEY:-$HOME/.ssh/id_rsa}"
SANDBOX_DIR="${SANDBOX_DIR:-/opt/nsmigrator}"
IMAGE_TAG="${IMAGE_TAG:-dev-local}"
GHCR_IMAGE="ghcr.io/${GHCR_USER}/nsmigrator-api"

# ── validate ──────────────────────────────────────────────────────────────────

if [[ -z "$SANDBOX_HOST" || -z "$GHCR_TOKEN" ]]; then
  echo "Error: SANDBOX_HOST and GHCR_TOKEN are required."
  echo ""
  echo "Usage:"
  echo "  SANDBOX_HOST=1.2.3.4 GHCR_TOKEN=ghp_xxx [SANDBOX_USER=root] \\"
  echo "    [SANDBOX_KEY=~/.ssh/id_rsa] [GHCR_USER=uponai8192] $0"
  echo ""
  echo "Get a token: github.com → Settings → Developer settings → PATs"
  echo "  Required scopes: write:packages, read:packages, repo"
  exit 1
fi

SSH_OPTS=(-i "$SANDBOX_KEY" -o StrictHostKeyChecking=accept-new)
REMOTE="${SANDBOX_USER}@${SANDBOX_HOST}"

# ── helpers ───────────────────────────────────────────────────────────────────

log() { echo "▶ $*"; }

# ── step 1: build ─────────────────────────────────────────────────────────────

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
log "Building ${GHCR_IMAGE}:${IMAGE_TAG} ..."
docker build \
  --tag "${GHCR_IMAGE}:${IMAGE_TAG}" \
  --tag "${GHCR_IMAGE}:latest" \
  "${REPO_ROOT}/apps/api"

# ── step 2: push to GHCR ─────────────────────────────────────────────────────

log "Pushing to GHCR ..."
echo "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin
docker push "${GHCR_IMAGE}:${IMAGE_TAG}"
docker push "${GHCR_IMAGE}:latest"

# ── step 3: upload compose file ───────────────────────────────────────────────

log "Uploading docker-compose.yml to ${REMOTE}:${SANDBOX_DIR} ..."
ssh "${SSH_OPTS[@]}" "$REMOTE" "mkdir -p ${SANDBOX_DIR}"
scp "${SSH_OPTS[@]}" "${REPO_ROOT}/docker-compose.yml" "${REMOTE}:${SANDBOX_DIR}/"

# ── step 4: pull + restart ────────────────────────────────────────────────────

log "Deploying on ${SANDBOX_HOST} ..."
ssh "${SSH_OPTS[@]}" "$REMOTE" bash -s << EOF
set -euo pipefail
cd ${SANDBOX_DIR}

echo "  Pulling image..."
echo "${GHCR_TOKEN}" | docker login ghcr.io -u "${GHCR_USER}" --password-stdin
docker pull "${GHCR_IMAGE}:${IMAGE_TAG}"

echo "  Starting backing services (postgres, redis, localstack)..."
docker compose up -d postgres redis localstack

echo "  Waiting for postgres to be healthy..."
until docker compose exec -T postgres pg_isready -U migrator -d migrator 2>/dev/null; do
  sleep 2
done

echo "  Running migrations..."
docker run --rm --env-file ${SANDBOX_DIR}/.env \\
  --network host \\
  "${GHCR_IMAGE}:${IMAGE_TAG}" \\
  python -m alembic upgrade head || echo "  WARNING: migration step failed — check manually"

echo "  Starting API..."
docker rm -f nsmigrator-api 2>/dev/null || true
docker run -d --name nsmigrator-api \\
  --env-file ${SANDBOX_DIR}/.env \\
  --network host \\
  --restart unless-stopped \\
  -p 8000:8000 \\
  "${GHCR_IMAGE}:${IMAGE_TAG}" \\
  uvicorn app.main:app --host 0.0.0.0 --port 8000

echo "  Starting Celery worker..."
docker rm -f nsmigrator-celery-worker 2>/dev/null || true
docker run -d --name nsmigrator-celery-worker \\
  --env-file ${SANDBOX_DIR}/.env \\
  --network host \\
  --restart unless-stopped \\
  "${GHCR_IMAGE}:${IMAGE_TAG}" \\
  python -m celery -A app.celery_app worker --loglevel=info

echo "  Pruning old images..."
docker image prune -f

docker ps --filter name=nsmigrator
EOF

log "Done. API should be up at http://${SANDBOX_HOST}:8000"
