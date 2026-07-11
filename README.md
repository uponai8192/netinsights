# NetSapiens Migration Tool

UponAI-branded multi-tenant SaaS for migrating NetSapiens tenants between platforms.
Hosted at https://netsapiens.uponai.com.

> **Phase 1 scaffold.** This commit boots the foundation only: Postgres + Redis via
> Docker Compose, a FastAPI backend with a `/health` endpoint, and a React frontend
> with a placeholder home page that pings the API. No auth, no database schema, no
> migration engine yet — those land in subsequent phases per
> [docs/ARCHITECTURE.md § 9](docs/ARCHITECTURE.md).

## Specs

The four load-bearing spec documents live in [docs/](docs/):

- [PRODUCT_SPEC.md](docs/PRODUCT_SPEC.md) — what the app does
- [ARCHITECTURE.md](docs/ARCHITECTURE.md) — tech stack, AWS infra, security
- [DATA_MODEL.md](docs/DATA_MODEL.md) — Postgres schema
- [NETSAPIENS_API_SPEC.md](docs/NETSAPIENS_API_SPEC.md) — NetSapiens v45 REST API findings

## Repo layout

```
apps/
  api/         FastAPI backend (Python 3.12, uv-managed)
  web/         React 19 frontend (Vite + Tailwind v4, pnpm-managed)
infra/
  terraform/   AWS infra (Phase 4+)
docs/          Specs and future runbook
.github/       CI workflows
```

## Prerequisites

- Docker (with Compose v2)
- Node 20.18+ and [pnpm](https://pnpm.io) 9+
- Python 3.12 and [uv](https://docs.astral.sh/uv/) latest
- [just](https://github.com/casey/just) — `brew install just`
- [pre-commit](https://pre-commit.com/) — `brew install pre-commit` or `pipx install pre-commit`

## First-time setup

```bash
just install                                  # uv sync + pnpm install + pre-commit install
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env.local
```

## Running locally

```bash
just dev
```

This brings up Postgres + Redis via Compose, then runs the FastAPI backend and the
Vite dev server in parallel. Then open:

- React app: http://localhost:5173
- FastAPI docs: http://localhost:8000/docs
- Health endpoint: http://localhost:8000/health

The placeholder home page at `localhost:5173` calls `/api/health` (proxied via Vite
to the backend) and renders the JSON. That's the boot smoke test — if you see a
green JSON blob, both services are up and talking.

Ctrl-C stops the api + web foreground processes; data services keep running in
Docker. Run `just down` to stop them.

## Common commands

```bash
just dev          # boot everything for local development
just down         # stop postgres + redis
just test         # pytest + web typecheck + web build
just lint         # ruff + eslint + tsc --noEmit (no autofix)
just format       # ruff + prettier with autofix
just hooks        # run all pre-commit hooks against the whole tree
just install      # reinstall after a fresh checkout
```

## CI

GitHub Actions runs lint, typecheck, tests, and a production build on every PR and
on pushes to `main`. See [.github/workflows/ci.yml](.github/workflows/ci.yml). No
deploy steps yet — those land in Phase 4+ when Terraform is introduced.

## Phase status

| Phase | Scope | Status |
|-------|-------|--------|
| 0 | Specs locked | Done |
| 1 | Foundation: scaffold → auth → tenants → invites → credentials → mappings | In progress (scaffold complete) |
| 2 | Pre-flight phase | Pending |
| 3 | Dry-run phase | Pending |
| 4 | Commit phase | Pending |
| 5 | Bulk mode + reporting + polish | Pending |
| 6+ | Billing, email, multi-user workspaces | Pending |
