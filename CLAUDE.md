# Claude Code project brief

This is the **NetSapiens Migration Tool** — a multi-tenant SaaS that lets VoIP
operators migrate a NetSapiens tenant (domain, users, devices, routing) from one
NetSapiens platform to another. Sold by UponAI as a paid product at
https://netsapiens.uponai.com.

## Load-bearing spec documents

Read these before suggesting any non-trivial change:

- [docs/PRODUCT_SPEC.md](docs/PRODUCT_SPEC.md) — what the app does, user roles, the
  10-gate migration journey, screens, hardcoded migration rules.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — tech stack, AWS infrastructure,
  security model, repo layout, phase rollout. § 8 governs the file tree, § 9 governs
  what's in scope per phase.
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md) — every Postgres table, column, enum, FK,
  index. The schema is intentionally tight; don't relax constraints without a reason.
- [docs/NETSAPIENS_API_SPEC.md](docs/NETSAPIENS_API_SPEC.md) — v45 REST API findings
  from a prior migration codebase: auth, endpoints, payload shapes, 28 production
  gotchas. The migration engine MUST source its NetSapiens behavior from here.

## Repo layout

```
apps/api/      FastAPI backend (Python 3.12, uv-managed)
apps/web/      React 19 + Vite frontend (pnpm-managed)
infra/         Terraform (Phase 4+, currently empty)
docs/          Specs + future RUNBOOK.md / THEME.md / MIGRATION_RULES.md
.github/       CI workflows
```

## Phase 1 scope (current)

Foundation only: scaffold (this commit), Auth0/Clerk wiring, tenants, invites,
credentials, domain mappings. **No migration engine code yet.** Pre-flight, dry-run,
and commit are Phases 2–4 respectively (see ARCHITECTURE.md § 9).

## Hard rules (from ARCHITECTURE.md § 4)

- **Tenant isolation**: every tenant-scoped query must filter by `tenant_id`. The
  SQLAlchemy session layer will enforce this once introduced — don't bypass it from
  route handlers.
- **Long-running work belongs in Celery**, never inside HTTP handlers. Migrations
  can take hours.
- **Credentials are never logged in plaintext.** Two-layer envelope encryption (KMS
  CMK + per-tenant DEK) per § 4.4. Plaintext exists only in the worker process at the
  moment of an outbound NetSapiens call.
- **No raw SQL with string concatenation** — parameterized queries everywhere.
- **`audit_log` is immutable** — DB-level trigger blocks UPDATE/DELETE.
- **No `dangerouslySetInnerHTML` in tenant-data rendering paths.**

## Common commands

`just dev`, `just test`, `just lint`, `just format`. See [README.md](README.md) and
[justfile](justfile).
