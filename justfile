# NetSapiens Migration Tool — common dev commands.
# Run `just` with no arguments to list recipes.

# Default: list available recipes
default:
    @just --list

# Boot data services (postgres + redis) and run api + web in parallel.
# Ctrl-C stops api + web; data services keep running. Use `just down` to stop them.
dev:
    docker compose up -d postgres redis localstack
    @just _dev-parallel

_dev-parallel:
    #!/usr/bin/env bash
    set -euo pipefail
    trap 'kill 0' EXIT INT TERM
    (cd apps/api && uv run uvicorn app.main:app --reload --port 8000) &
    (cd apps/web && pnpm dev) &
    wait

# Stop background data services
down:
    docker compose down

# Run the Celery worker locally (foreground; default queue only — for
# capture work, use `just capture-worker` in a second terminal).
worker:
    cd apps/api && uv run celery -A app.celery_app worker --loglevel=info \
        --concurrency=4 --queues=celery

# Run the dedicated capture worker locally. Routes preflight.start
# only — keeps a bulk-capture batch from starving migration throughput.
capture-worker:
    cd apps/api && uv run celery -A app.celery_app worker --loglevel=info \
        --concurrency=4 --queues=capture --hostname=capture@%h

# Run both Celery workers as Docker Compose services (detached)
worker-d:
    docker compose up -d celery-worker celery-capture-worker

# Run all tests
test:
    docker compose up -d postgres localstack
    cd apps/api && uv run pytest
    cd apps/web && pnpm typecheck && pnpm build && pnpm test

# Run all linters (no autofix). Mirrors what CI runs.
lint:
    cd apps/api && uv run ruff check .
    cd apps/api && uv run ruff format --check .
    cd apps/web && pnpm lint
    cd apps/web && pnpm typecheck

# Apply autofixes / format everything
format:
    cd apps/api && uv run ruff check --fix .
    cd apps/api && uv run ruff format .
    cd apps/web && pnpm format

# Install all dependencies (after a fresh checkout)
install:
    cd apps/api && uv sync --all-extras --dev
    cd apps/web && pnpm install
    pre-commit install

# Run pre-commit on all files
hooks:
    pre-commit run --all-files

# Apply all pending Alembic migrations against $DATABASE_URL
db-migrate:
    cd apps/api && uv run alembic upgrade head

# Roll back one Alembic revision
db-rollback:
    cd apps/api && uv run alembic downgrade -1

# Generate a new Alembic revision from model diffs.
# Usage: just db-revision "add foo table"
db-revision MSG:
    cd apps/api && uv run alembic revision --autogenerate -m "{{MSG}}"

# Seed the first uponai_admin user. EMAIL must already exist in Auth0
# with the uponai_admin role assigned. Idempotent.
#
# Invoked as a module so apps/api is on sys.path and `app.auth.*` imports work,
# mirroring how pytest and `uvicorn app.main:app` already run in this repo.
bootstrap-admin EMAIL:
    cd apps/api && uv run python -m scripts.bootstrap_admin --email "{{EMAIL}}"

# Open a psql shell against the dev Postgres for manual verification.
db-shell:
    docker compose exec postgres psql -U migrator -d migrator

# Idempotent CMK bootstrap for LocalStack (dev) or AWS (staging/prod).
# Reads alias from $KMS_KEY_ID. Creates the key + alias if absent; no-op if present.
bootstrap-kms:
    cd apps/api && uv run python -m scripts.bootstrap_kms

# Reseed a platform_credentials row's encrypted envelope from a known
# plaintext. Use after CMK loss (LocalStack restart) or when migrating
# to DEV_KMS_BYPASS. Plaintext payload comes from stdin. See
# apps/api/scripts/reseed_credential.py for shape.
# Usage: echo '{"client_id":"x",...}' | just reseed-credential <uuid>
reseed-credential CRED_ID:
    cd apps/api && uv run python -m scripts.reseed_credential "{{CRED_ID}}"

# Repeatable abc live-dev bootstrap: alembic upgrade + seed rows.
bootstrap-live-dev:
    # Recovers prerequisites after a dev-database loss (Docker
    # postgres_data volume reset or fresh checkout). Idempotent.
    # Secrets come from /tmp/abc_creds.json or $ABC_CREDS_JSON; never
    # hardcoded, never committed.
    #
    # Runs ``alembic upgrade head`` FIRST. A fresh postgres_data volume
    # starts at zero schema; data bootstrap fails if the schema is
    # behind any column the inserts reference (Phase 2-vi.1 smoke
    # caught the alembic 020 column missing in this state).
    cd apps/api && uv run alembic upgrade head
    cd apps/api && uv run python -m scripts.bootstrap_live_dev

# Phase 3-MVP migration with review banner + safety gates.
#
# Three modes via the wrapper at scripts/migrate_domain_review.py:
#   - migrate-review:  read-only banner, NO writes anywhere
#   - migrate-dry-run: banner + migrate_domain.py --dry-run (no destination writes)
#   - migrate-commit:  banner + typed-destination-domain confirmation
#                      + migrate_domain.py REAL write (no rollback)
#
# Always start with migrate-dry-run; only proceed to migrate-commit
# after reviewing entity counts, destination domain, and
# provisioning_core_server status in the banner.

# Read-only review of a preflight_run. Shows banner; no writes.
migrate-review PREFLIGHT_RUN_ID:
    cd apps/api && uv run python scripts/migrate_domain_review.py "{{PREFLIGHT_RUN_ID}}"

# Dry-run a Phase 3-MVP migration. Banner + chain validation; no destination writes.
migrate-dry-run PREFLIGHT_RUN_ID:
    cd apps/api && uv run python scripts/migrate_domain_review.py "{{PREFLIGHT_RUN_ID}}" --dry-run

# LIVE WRITE. Banner + typed-destination-domain confirmation + real migration.
# Phase 3-MVP has no rollback — undo is manual. Type the destination domain
# at the prompt exactly to proceed; ctrl-c or mismatch aborts.
migrate-commit PREFLIGHT_RUN_ID:
    cd apps/api && uv run python scripts/migrate_domain_review.py "{{PREFLIGHT_RUN_ID}}" --commit
