#!/usr/bin/env bash
# redeploy.sh — one-command "git pull + rebuild + restart" for the
# nsmigrator stack on the production / sandbox host.
#
# Eliminates the 10-command rebuild dance after every code fix.
# Live-surfaced 2026-05-27: shipped fixes lost ~20 min/session to
# manual git pull → docker build → rm + run × 2 → verify.
#
# Usage from anywhere on the host:
#   bash ~/Netsapiens_New/scripts/redeploy.sh
#
# Or after running once:
#   ~/Netsapiens_New/scripts/redeploy.sh
#
# To skip the web rebuild (saves ~60-90s when only api/worker changed):
#   SKIP_WEB=1 bash ~/Netsapiens_New/scripts/redeploy.sh
#
# What it does:
#   1. cd to repo root + git pull (origin/main)
#   2. docker build the API image
#   3. recreate the api + celery-worker containers from the new image
#   4. wait for /api/health to return 200
#   5. docker build the WEB image (multi-stage: pnpm build → nginx)
#   6. recreate the nsmigrator-web container from the new image
#   7. wait for the web container's HTTP to return 200 on its port
#   8. print the deployed commit + a sanity-check on what's in the
#      running worker
#
# Doesn't touch postgres / redis / localstack / nginx-proxy-manager.
# If the compose-managed services (postgres / redis) need updating,
# run ``sudo docker compose up -d`` once from the repo root.

set -euo pipefail

REPO_DIR="${REPO_DIR:-$HOME/Netsapiens_New}"
IMAGE_TAG="${IMAGE_TAG:-nsmigrator-api:latest}"
NETWORK="${NETWORK:-nsmigrator_default}"
API_CONTAINER="${API_CONTAINER:-nsmigrator-api}"
WORKER_CONTAINER="${WORKER_CONTAINER:-nsmigrator-celery-worker}"
WEB_IMAGE_TAG="${WEB_IMAGE_TAG:-nsmigrator-web:latest}"
WEB_CONTAINER="${WEB_CONTAINER:-nsmigrator-web}"
WEB_HOST_PORT="${WEB_HOST_PORT:-8080}"
SKIP_WEB="${SKIP_WEB:-0}"

log() { echo "▶ $*"; }
fail() { echo "✗ $*" >&2; exit 1; }

[[ -d "$REPO_DIR" ]] || fail "Repo dir not found: $REPO_DIR (set REPO_DIR)"
[[ -f "$REPO_DIR/.env" ]] || fail ".env not found at $REPO_DIR/.env — containers would start with no env vars (silent footgun, 2026-05-29 incident)"

cd "$REPO_DIR"

log "Pulling origin/main into $REPO_DIR"
git pull origin main

NEW_COMMIT=$(git log -1 --oneline)
log "Now at: $NEW_COMMIT"

log "Building $IMAGE_TAG (cache enabled — runs ~5s when no source changed)"
sudo docker build -t "$IMAGE_TAG" apps/api

log "Recreating $API_CONTAINER + $WORKER_CONTAINER"
sudo docker rm -f "$API_CONTAINER" "$WORKER_CONTAINER" 2>/dev/null || true

sudo docker run -d --name "$API_CONTAINER" \
  --env-file "$REPO_DIR/.env" \
  --network "$NETWORK" \
  --restart unless-stopped \
  -p 8000:8000 \
  "$IMAGE_TAG"

sudo docker run -d --name "$WORKER_CONTAINER" \
  --env-file "$REPO_DIR/.env" \
  --network "$NETWORK" \
  --restart unless-stopped \
  "$IMAGE_TAG" \
  python -m celery -A app.celery_app worker --loglevel=info

log "Waiting for /api/health (up to 30s)..."
for i in {1..30}; do
  if curl -sf -o /dev/null http://localhost:8000/api/health; then
    log "API healthy after ${i}s"
    break
  fi
  if [[ "$i" -eq 30 ]]; then
    fail "API did not become healthy within 30s — check 'sudo docker logs $API_CONTAINER'"
  fi
  sleep 1
done

if [[ "$SKIP_WEB" == "1" ]]; then
  log "SKIP_WEB=1 — skipping web rebuild"
else
  log "Building $WEB_IMAGE_TAG (multi-stage: pnpm install → pnpm build → nginx; ~60-90s when deps unchanged)"
  sudo docker build -t "$WEB_IMAGE_TAG" apps/web

  log "Recreating $WEB_CONTAINER"
  sudo docker rm -f "$WEB_CONTAINER" 2>/dev/null || true
  sudo docker run -d --name "$WEB_CONTAINER" \
    --network "$NETWORK" \
    --restart unless-stopped \
    -p "${WEB_HOST_PORT}:80" \
    "$WEB_IMAGE_TAG"

  log "Waiting for web on :${WEB_HOST_PORT} (up to 15s)..."
  for i in {1..15}; do
    if curl -sf -o /dev/null "http://localhost:${WEB_HOST_PORT}/"; then
      log "Web healthy after ${i}s"
      break
    fi
    if [[ "$i" -eq 15 ]]; then
      fail "Web did not become healthy within 15s — check 'sudo docker logs $WEB_CONTAINER'"
    fi
    sleep 1
  done
fi

log "Confirming worker startup registered both tasks (sleeps 3s for the worker to log them)"
sleep 3
sudo docker logs --tail 60 "$WORKER_CONTAINER" 2>&1 | grep -E "preflight.start|migration.start" | head -4 || \
  echo "  (no task-registration lines yet — give it another moment and re-check 'sudo docker logs $WORKER_CONTAINER')"

log "Done. Deployed: $NEW_COMMIT"
