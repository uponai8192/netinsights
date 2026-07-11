# apps/api

FastAPI backend for the NetSapiens Migration Tool.

## Stack

- Python 3.12 (managed via [uv](https://docs.astral.sh/uv/))
- FastAPI, Pydantic v2, SQLAlchemy 2 async, Alembic, httpx, Celery, structlog

## First-time setup

```bash
uv sync --all-extras --dev
cp .env.example .env
```

## Running

```bash
uv run uvicorn app.main:app --reload --port 8000
```

Then visit http://localhost:8000/docs for the OpenAPI UI, or
http://localhost:8000/health for the liveness probe.

## Tests

```bash
uv run pytest
```

## Linting / formatting

```bash
uv run ruff check .       # lint
uv run ruff check --fix . # lint with autofix
uv run ruff format .      # format
```

## Layout

```
app/
  main.py          FastAPI app factory
  config.py        Pydantic settings (loads .env)
  routers/         HTTP route modules (e.g. health.py)
  models/          SQLAlchemy models (added Phase 1.5)
  services/        Domain services (added Phase 1.5)
  engine/          Migration engine — standalone-importable, mode-aware
                   (preflight | dryrun | commit). Empty until Phase 2.
alembic/           Database migrations (added Phase 1.5)
tests/             Pytest tests
```

The `engine/` package is intentionally separable from the web layer — see
[docs/ARCHITECTURE.md § 6](../../docs/ARCHITECTURE.md). It will not import from
`routers/` or `services/`; the web app imports from it.
