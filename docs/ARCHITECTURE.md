# NetSapiens Migration Tool — Architecture Spec

**Document version:** 1.0 (Phase 1 brief)
**Audience:** UponAI, project developer, future maintainers
**Companion docs:** `PRODUCT_SPEC.md`, `DATA_MODEL.md`, `NETSAPIENS_API_SPEC.md`

---

## 1. Architecture summary

A multi-tenant SaaS web application hosted on AWS. React frontend, Python (FastAPI) backend, Postgres database, Celery + Redis for background jobs, AWS KMS for credential encryption. Every long-running migration runs as a queued job, never inside an HTTP request.

```
[ Client browser ]
        │  HTTPS
        ▼
[ CloudFront ] ─── static assets ──> [ S3: React build ]
        │
        └─ /api/* ─────────────────> [ ALB ] ──> [ ECS Fargate: FastAPI ]
                                                       │
                                                       ├──> [ RDS Postgres ]
                                                       ├──> [ ElastiCache Redis ] (job queue + cache)
                                                       ├──> [ KMS ] (envelope encrypt creds)
                                                       ├──> [ Secrets Manager ] (app secrets)
                                                       └──> [ S3: migration reports ]

                  [ ECS Fargate: Celery workers ] ──┐
                  [ ECS Fargate: Celery beat ]       ├─ same RDS / Redis / KMS / S3
                                                     │
                                                     └─> outbound: NetSapiens API (source + dest)
```

---

## 2. Tech stack

### 2.1 Frontend
- **React 18** with **TypeScript**
- **Vite** for build tooling
- **shadcn/ui** + **Tailwind CSS** for components and styling — gives us owned, themeable components without vendor lock
- **TanStack Query** (React Query) for server state
- **React Router** for routing
- **Zod** for runtime validation of API responses (matches backend Pydantic schemas)

### 2.2 Backend
- **Python 3.12**
- **FastAPI** — async web framework with automatic OpenAPI docs
- **Pydantic v2** — request/response validation, type safety on every NetSapiens payload
- **SQLAlchemy 2.0** (async) — ORM
- **Alembic** — database migrations
- **httpx** (async) — outbound HTTP to NetSapiens APIs
- **Celery** — background job queue
- **Redis** — Celery broker + result backend + general cache
- **structlog** — structured JSON logs

### 2.3 Database
- **PostgreSQL 16** on Amazon RDS
- Single database, multi-tenant via `tenant_id` column on every tenant-scoped table
- Read replica added in Phase 2+ if needed (not for ~25 tenants)

### 2.4 Infrastructure as code
- **Terraform** for all AWS resources
- Environments: `dev`, `staging`, `prod` (separate AWS accounts ideally; minimum separate VPCs)

### 2.5 CI/CD
- **GitHub Actions**
- On PR: lint, typecheck, unit tests, integration tests against ephemeral Postgres
- On merge to `main`: deploy to staging automatically
- Manual approval to promote staging build to prod

---

## 3. AWS infrastructure

### 3.1 Compute
- **ECS Fargate** for both the FastAPI app and Celery workers
- Three services in the cluster:
  - `api` — FastAPI behind an ALB (2 tasks min, autoscale on CPU)
  - `worker` — Celery workers (2 tasks min, autoscale on queue depth)
  - `beat` — Celery beat for scheduled jobs (single task)
- No EC2, no Kubernetes. Fargate is the right call at this scale.

### 3.2 Database
- **RDS for PostgreSQL 16**, `db.t4g.medium` to start, in private subnets, multi-AZ for prod
- Automated backups, 30-day retention
- Encryption at rest with KMS

### 3.3 Cache / queue
- **ElastiCache Redis 7**, `cache.t4g.small` to start, single-AZ for staging, multi-AZ for prod
- Used for Celery broker, result backend, and rate-limit counters

### 3.4 Storage
- **S3 bucket: `netsapiens-migrator-reports-{env}`** — migration reports, dry-run diffs, exports. Versioned. Server-side encrypted with KMS. Lifecycle rule: transition to Glacier after 90 days, expire after 1 year.
- **S3 bucket: `netsapiens-migrator-frontend-{env}`** — React production build. Served via CloudFront.

### 3.5 Networking
- VPC with public + private subnets across 2 AZs (3 AZs in prod)
- ALB in public subnets, ECS tasks in private subnets
- RDS and ElastiCache in private subnets, no public access
- NAT Gateway for outbound internet from private subnets (calling NetSapiens APIs)
- WAF rules on the ALB: rate limiting, common-attack ruleset, geo-blocking optional

### 3.6 Secrets and crypto
- **AWS Secrets Manager** — app-level secrets: DB connection string, JWT signing key, third-party API keys (Auth0, Sentry, etc.)
- **AWS KMS** — customer master key (CMK) used for envelope encryption of tenant NetSapiens credentials. One CMK per environment. Key rotation: annual.

### 3.7 Domains and DNS
- **Route 53** hosted zone for `uponai.com` (existing) — add CNAME or alias for `netsapiens.uponai.com`
- **ACM** certificate for `netsapiens.uponai.com` and any wildcard needs
- **CloudFront** distribution serves the SPA, routes `/api/*` to the ALB

### 3.8 Observability
- **CloudWatch Logs** — all ECS tasks ship structured JSON logs
- **CloudWatch Metrics + Alarms** — alarms on: API 5xx rate, queue depth, RDS CPU, RDS connections, worker failures, KMS errors
- **AWS X-Ray** for request tracing
- **Sentry** for application errors (recommended; cheap, easy)

### 3.9 Cost estimate (steady state, 25 tenants light usage)
- ECS Fargate: ~$80–120/mo
- RDS Postgres (db.t4g.medium multi-AZ): ~$120/mo
- ElastiCache Redis (cache.t4g.small): ~$25/mo
- ALB + CloudFront + S3 + Route 53 + KMS + NAT: ~$80/mo
- Total: ~$300–400/mo prod, plus a smaller staging environment

---

## 4. Security model

### 4.1 Authentication
- **Auth0** (recommended) or **Clerk** as the auth provider
- Provides: invite-by-email flow, JWT issuance, password policies, MFA option, audit logs
- Backend validates JWTs on every request via Auth0's public JWKS
- We do not roll our own auth system. Period.

### 4.2 Authorization
- Two roles: `uponai_admin`, `tenant_user`
- Every API endpoint declares required role(s)
- Every tenant-scoped query is forced to filter by the authenticated user's `tenant_id` at the SQLAlchemy session layer — not optional, not bypassable from a route handler
- UponAI admins use a separate "impersonation" mechanism that injects `tenant_id` into the session with read-only flag set, fully audit-logged

### 4.3 Tenant isolation
- Every tenant-scoped table has a `tenant_id` foreign key to `tenants`
- Application-layer enforcement via SQLAlchemy event hooks: every query against a tenant-scoped table without an explicit `tenant_id` filter raises an exception in tests and returns empty in prod
- Postgres row-level security (RLS) is added in Phase 2 as defense-in-depth (not Phase 1 — would slow initial dev for 25-tenant scale)

### 4.4 Credential encryption (NetSapiens API keys)
- Two-layer envelope encryption:
  1. KMS CMK encrypts a per-credential-row data key (DEK)
  2. The DEK encrypts the credential blob (AES-256-GCM)
- Stored in DB: encrypted DEK + encrypted credential blob + IV + auth tag
- Plaintext credentials are decrypted **only** in the worker process at the moment they're needed for an outbound NetSapiens call, held in memory, never logged
- Sensitive fields are scrubbed from log output via structlog processors
- Credential deletion: encrypted DEK and blob are nulled. Audit log records "credentials deleted" — the existence is permanent, the data is gone.

#### 4.4.1 KMS in production

The credential envelope encryption infrastructure built in Phase 1.4a uses
LocalStack KMS in dev. In production AWS deployments, the same code paths
talk to real AWS KMS via standard boto3 credential resolution.

**Key naming convention.** Production keys use the same alias shape as dev:
`alias/netsapiens-migration-tool/credentials`. The alias points to a
symmetric ENCRYPT_DECRYPT customer master key (CMK) in the deployment
region. Dev (LocalStack) and prod (AWS) differ only in the underlying key
backing the alias; the env-var shape and the application code are
identical across environments.

**IAM permissions.** The Fargate task roles for the `api` and `worker`
services each require a subset of the following on the
credential-encryption CMK:

- `kms:Encrypt` — `api` only, on credential save
- `kms:Decrypt` — `worker` only, on every outbound NetSapiens call
- `kms:DescribeKey` — `api` only, for startup / bootstrap verification

The roles do not require `kms:CreateKey` or `kms:CreateAlias` in
production — those are operational concerns handled out-of-band during
initial deploy. The `bootstrap_kms.py` script
(`apps/api/scripts/bootstrap_kms.py`) is a dev convenience for
LocalStack; in production, the CMK and its alias are provisioned by
Terraform during deploy (Phase 5; see § 9).

**Auth in production.** `AWS_ENDPOINT_URL` is unset (boto3 talks to real
KMS). `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are unset (boto3
falls back through its credential chain to the Fargate task role via
IMDSv2). The `Settings.aws_access_key_id` / `aws_secret_access_key`
fields are populated only in dev; in prod they remain `None` and boto3's
fallback handles auth transparently. See the `_boto3_kwargs` docstring
in `apps/api/app/services/kms_bootstrap.py` for the dev-vs-prod
boto3-kwargs handling.

**Cross-references.** Per-credential-row DEK schema details in
`DATA_MODEL.md` § 2.4 (`platform_credentials.encrypted_dek`,
`encrypted_payload`, `iv`, `auth_tag`). Outbound rate-limiting that
consumes decrypted credentials in `NETSAPIENS_API_SPEC.md` § 5.4 and
`ARCHITECTURE.md` § 11.

**Out of scope for Phase 1.4.** Key rotation policy, multi-region key
replication, CloudTrail audit configuration for KMS calls, and the
Terraform module that creates the CMK are deferred to Phase 5. This
section documents the contract between application code and KMS in
production; the deployment automation is a separate concern.

### 4.5 Transport
- TLS 1.2+ everywhere. CloudFront enforces HTTPS, ALB enforces HTTPS, RDS connections use TLS.
- Outbound calls to NetSapiens use TLS, certificate validation on.

### 4.6 Secrets handling
- No secrets in code. No secrets in env vars committed to git.
- Local dev: `.env` file gitignored, `.env.example` committed
- Staging/prod: ECS task definitions reference Secrets Manager ARNs

### 4.7 Common attacks
- **SQL injection:** SQLAlchemy parameterized queries everywhere. No raw SQL with string concat.
- **XSS:** React escapes by default. No `dangerouslySetInnerHTML` in tenant-data rendering paths.
- **CSRF:** JWT in `Authorization` header (not cookie), so CSRF is mostly moot. SameSite=Strict on the auth cookie if Auth0 sets one.
- **Auth bypass:** every route requires JWT. Health check (`/health`) and signup-from-invite are the only unauthenticated endpoints.
- **IDOR:** tenant_id enforcement at the ORM layer. No route handler accepts a tenant_id from request input.

### 4.8 Compliance posture
- Phase 1: not pursuing formal certs (SOC 2, HIPAA) but architecting toward them.
- Audit log, encryption at rest, encryption in transit, least-privilege IAM roles, MFA on admin accounts — all present from day one so a future SOC 2 audit isn't a rebuild.
- Some clients are healthcare-adjacent (senior living, IYA Medical). HIPAA BAA conversations possible in Phase 3+.

---

## 5. Data flow: a migration commit

Tracing one operation end-to-end so the system is concrete:

1. Client clicks **Commit** in browser. React calls `POST /api/migrations/{id}/commit`.
2. FastAPI handler validates JWT, validates user owns this migration, validates pre-flight + dry-run are both approved.
3. Handler creates a `MigrationJob` row (status=`queued`), enqueues a Celery task with `migration_id` only — no credentials in the queue.
4. Handler returns `202 Accepted` with the job ID. Client subscribes to live progress via polling (Phase 1) or WebSocket (Phase 2+).
5. Celery worker picks up the task. Loads migration, loads tenant credentials, calls KMS to decrypt.
6. Worker executes the migration engine:
   - For each entity type in dependency order:
     - Read from source (httpx async, paginated)
     - Transform (apply domain remap, postscript override, password rule, MAC provisioning suppression)
     - Write to destination
     - On success: write checkpoint row
     - On failure: write failed-entity row, decide retry policy
   - Stream progress events into a Redis pub/sub channel
6. Frontend polls `GET /api/migrations/{id}/progress`, gets latest events.
7. On completion: worker writes summary, generates report (JSON to S3, optional PDF), marks job `completed`, fires in-app notification.
8. Client sees completion banner, downloads report, sees full audit trail.

If the worker dies mid-migration:
- Celery's visibility timeout means the task is re-queued.
- Worker reloads migration, sees existing checkpoints, resumes at the next un-checkpointed entity.
- No double-writes because every entity write is preceded by a "does this exist on destination?" check, and post-write checkpointing.

---

## 6. The migration engine

The engine is a Python module independent of the web app. It exposes:

```python
class MigrationEngine:
    def __init__(self, source_creds, dest_creds, mapping, mode: Literal['preflight','dryrun','commit']):
        ...

    async def run(self, on_event: Callable[[Event], None]) -> MigrationResult:
        ...
```

- **Mode controls behavior:**
  - `preflight`: read-only, validates and counts. Does not call destination writes.
  - `dryrun`: full read pipeline, transforms applied, all destination writes intercepted by a dry-run http client that records intent but doesn't send.
  - `commit`: real reads, real writes, checkpointing on.
- **Engine is testable in isolation** without the web app. Unit tests mock httpx; integration tests run against a NetSapiens sandbox.
- **All NetSapiens-specific knowledge** (endpoints, payload shapes, gotchas) lives in the engine, sourced from `NETSAPIENS_API_SPEC.md`.

This separation matters: the engine should be replaceable/testable/auditable. The web app is a thin layer on top.

---

## 7. Frontend design language

The product is presented as an UponAI product. Design tokens (colors, typography, spacing, button styles) are extracted from https://uponai.com.

Direction:
- **Dark mode default** (matches UponAI homepage), with light mode toggle
- **Modern AI-product aesthetic** — sharp typography, generous spacing, clear hierarchy
- **UponAI logo** in top-left of every screen
- **UponAI palette** — developer extracts CSS custom properties from uponai.com and ports them into the app's Tailwind theme
- **Component library:** shadcn/ui as the base; theme overridden to match UponAI tokens
- **Iconography:** Lucide icons (free, MIT, ships with shadcn)
- **Tone:** professional, technical, confident — not cute. This is an admin tool for VoIP operators, not a consumer app.

A `THEME.md` document is added during Phase 1 once the developer has extracted tokens, so the design language is captured outside `globals.css`.

---

## 8. Repository layout

Single monorepo:

```
netsapiens-migrator/
  apps/
    web/                  # React frontend
      src/
      package.json
      vite.config.ts
    api/                  # FastAPI backend
      app/
        routers/
        models/
        services/
        engine/           # migration engine, importable standalone
      tests/
      pyproject.toml
      alembic/
  infra/
    terraform/
      modules/
      environments/
        dev/
        staging/
        prod/
  docs/
    PRODUCT_SPEC.md
    ARCHITECTURE.md
    DATA_MODEL.md
    NETSAPIENS_API_SPEC.md
    MIGRATION_RULES.md      (added during build)
    THEME.md                (added during build)
    RUNBOOK.md              (added during ops phase)
  .github/
    workflows/
  CLAUDE.md                  # project brief for Claude Code
  README.md
```

---

## 9. Deployment phases

| Phase | Scope | Acceptance |
|-------|-------|------------|
| 0 | Specs (this document and siblings) reviewed and locked | Developer + Jody sign off |
| 1 | Foundation: auth, tenants, invites, credentials, mappings | Tenant can sign up, add valid creds, save a mapping. No migration logic yet. |
| 2 | Pre-flight phase live | Tenant can run pre-flight, see counts and blockers |
| 3 | Dry-run phase live | Tenant can run dry-run, see full diff report. Zero destination writes. |
| 4 | Commit phase live | Tenant can run real migration of one domain end-to-end. Phones re-register. |
| 5 | Bulk mode + reporting + polish | Multi-domain selection, downloadable PDF reports, full notification center |
| 6+ | Billing (Stripe), email notifications, multi-user workspaces | TBD |

Each phase ends with a developer review against the spec. No phase advances until the prior one is real.

---

## 10. Decisions captured

- **Python over Node:** Pydantic + FastAPI gives us payload-shape integrity that the previous build lacked. Migrations are I/O-bound, so Python's async is plenty fast.
- **Auth0/Clerk over rolling own auth:** invite-by-email and RBAC are commodities now. Don't waste weeks rebuilding them.
- **Postgres over SQLite/Mongo:** referential integrity matters for audit logs and tenant data.
- **Celery over "just async":** migrations can take hours. They cannot live inside an HTTP request.
- **shadcn/ui over a paid component library:** owned components, Tailwind-native, free, themeable.
- **Single-region (us-east-1) for Phase 1:** 25 tenants, US-based clients, no need for multi-region complexity yet.
- **Monorepo over polyrepo:** one team, tightly coupled frontend/backend types, easier CI.

---

## 11. Rate limiting

Two distinct layers, with separate implementations:

- **Inbound** protects this tool's own HTTP endpoints from its clients
- **Outbound** protects the NetSapiens platforms we're calling from us

Protocol decisions — the 5 RPS conservative default per destination host, the
Redis-backed token bucket, minimum-wins for conflicting per-tenant config,
latency-drift alerting, heavy-ops single-flight, kill-switch behavior — are
settled in `NETSAPIENS_API_SPEC.md` § 5.4. This section covers the *how*.

### 11.1 Inbound (slowapi at the FastAPI layer)

`slowapi` is initialized once per FastAPI app instance with a Redis backend
configured from env (`REDIS_URL`, `REDIS_RATE_LIMIT_DB`). The `Limiter`
instance is attached to `app.state` and exposed as a dependency.

Endpoints declare limits via decorator:

```
@router.post("/api/credentials")
@limiter.limit("30/minute")
async def create_credential(...): ...
```

Key derivation by endpoint category:

- **Authenticated endpoints** (everything under `/api/*` requiring JWT) —
  key on `current_tenant_id_var`. A noisy client cannot exhaust a peer
  tenant's budget.
- **Unauthenticated endpoints** (`/signup/*`, public health checks) —
  key on client IP via `slowapi`'s default `get_remote_address`. This
  is the only case where IP-based limiting applies; authenticated paths
  are tenant-scoped.

Limit ceilings are set per endpoint category, not per route. Categories and
their defaults live in `app.core.rate_limits` as a single source of truth;
individual route decorators reference the category constants rather than
hardcoding strings. Specific ceilings are calibrated during Phase 2 against
observed usage patterns — initial defaults are deliberately generous
(starting envelope, not platform contract) so the limiter doesn't impede
normal use during early operation.

Limiter responses are standard `429 Too Many Requests` with a `Retry-After`
header. The 429 handler is centralized to emit a structured log line with
the tenant ID (or IP), the endpoint category, and the remaining budget,
so operators can identify abusive clients without reading every request log.

### 11.2 Outbound (Redis token bucket consumed by the engine)

The token bucket is implemented as a single Lua script executed atomically
against Redis. One bucket per destination host, keyed
`ratelimit:ns:{host}` where `{host}` is the netloc parsed from
`platform_credentials.base_url`. Source-side reads use the same key pattern
and the same Lua script against the source host (§ 5.4 is explicit that
source-side reads share the same throttling discipline).

The Lua script:

1. Takes (key, refill_rate, burst_capacity, now_ms) as arguments
2. Reads current token count and last-refill timestamp from the bucket
3. Refills tokens based on elapsed time since last refill, capped at burst
4. If tokens ≥ 1, decrements and returns success
5. If tokens < 1, returns the milliseconds-until-next-token

The caller (the migration engine's NetSapiens HTTP client) handles
bucket-empty responses by awaiting the returned delay with jitter, then
retrying acquisition. Acquisition happens inside the HTTP client wrapper,
not in business logic — entity readers and writers see a normal async
call; throttling is invisible at the call site.

**Effective rate resolution at startup.** On engine startup, for each
unique host across all `platform_credentials` rows, the engine reads all
configured `rate_limit_rps` and `rate_limit_burst` values for that host,
takes the minimum non-null value for each (falling back to env defaults
when all are null), and writes the resolved values into the bucket's
Redis state. Conflicts — multiple non-null configs for the same host
disagreeing — emit a structured warning log per § 5.4 so operators can
see the divergence. Recomputation runs on credential save/delete events
as well as startup; the engine cannot miss a config change because the
bucket is the only source of truth at runtime.

**Per-credential overrides.** See `DATA_MODEL.md` § 2.4 for the
`rate_limit_rps` and `rate_limit_burst` columns on `platform_credentials`,
including the CHECK constraints that prevent zero or negative values at
the DB layer.

### 11.3 Integration with the migration engine

The migration engine's worker architecture is documented in § 6. The rate
limiter integrates at two points:

- **HTTP client wrapper** — every outbound call to a NetSapiens host
  passes through `app.engine.http.NetSapiensClient`, which calls the
  bucket-acquire Lua script before issuing the underlying httpx request.
  Acquisition is the first line of the wrapper's request method; an
  acquisition that exceeds a configured max-wait threshold raises a
  `RateLimitTimeout` exception, surfaced to the worker as a recoverable
  error.
- **Single-flight gate for heavy ops** — `/cdrs` queries, recording
  fetches, TTS uploads, multipart media uploads, `/backup`, `/restore`,
  and `POST /domains` (see § 5.4) pass through an additional gate
  keyed `singleflight:ns:{host}:{op_class}` that allows at most one
  concurrent invocation per host per op class. Implemented as a Redis
  SETNX with TTL matched to the operation's expected duration plus margin.

Workers (Celery tasks) do not check the rate limit directly — they call
the HTTP client wrapper, which encapsulates the limiter. Workers also do
not implement single-flight; that gate is also inside the wrapper. This
keeps worker code focused on migration logic, not throttling mechanics.

### 11.4 Latency-drift monitoring and kill switch

The HTTP client wrapper records each request's response time keyed by
`(host, endpoint_class)`. A background task in the engine maintains rolling
p95 estimates and compares against trailing baselines per § 5.4's
latency-drift discipline. When drift triggers automatic rate halving, the
wrapper updates the bucket's refill rate atomically via the same Lua
script's parameter inputs. Persistent degradation publishes a job-level
pause event to the engine's control plane.

**Kill switch.** A Redis flag at `migration:kill_switch:enabled` is checked
by the HTTP client wrapper between acquisition and request issuance. When
set, the wrapper raises `KillSwitchEngaged` immediately, halting all
outbound NetSapiens traffic for all tenants until cleared. The flag is
set either:

- Automatically by the latency-drift monitor on sustained severe degradation
- Manually by an UponAI admin via an internal operator console

The operator console UX for triggering and clearing the kill switch is
deferred to Phase 2; the runtime check at the wrapper layer is built in
Phase 2 alongside the rate limiter itself.

### 11.5 Observability

Both layers emit structured logs and Prometheus-format metrics:

- **Inbound** — request count by endpoint category and outcome
  (allowed / 429), per-tenant request rate, p95 acquisition decision latency
- **Outbound** — bucket-empty events per host, time-spent-waiting
  histogram per host, effective rate per host (after conflict resolution),
  single-flight contention events, latency-drift halving events,
  kill-switch state changes

Specific metric names and label cardinality are Phase 2 calibration items.
The principle is that operators must be able to answer "is the limiter
the reason this migration is slow?" without reading request logs —
metrics alone should be sufficient.

The 5 RPS conservative default per § 5.4 means the outbound limiter is
expected to be the dominant constraint on migration throughput. Making
that visible at the dashboard layer is non-optional infrastructure;
operators who don't see the throttle can't reason about whether to raise
the per-credential override.

---

## 12. Webhook receivers

This section covers the implementation of the webhook delivery mechanism
specified in `NETSAPIENS_API_SPEC.md` § 8. Protocol decisions — POST-409-PUT
subscription registration, HMAC validation, idempotency, queue-and-ack
pattern, DLQ, structured logging, renewal scheduler — are settled there.
This section covers the *how*: endpoint topology, Celery task shapes,
Redis usage patterns, monitoring hooks.

**Responsibility split.** The webhook receiver is split cleanly across
the two halves of the system documented in § 6:

- **Web app side (FastAPI)** — accepts the HTTP request, validates the
  HMAC signature, enqueues the raw payload plus delivery metadata,
  returns 2xx. Knows nothing about audit-log schema, entity types, or
  reconciliation logic. Boring infrastructure.
- **Engine side (Celery workers)** — consumes the queue, parses the
  raw payload into the `Auditlog` schema (§ 6.17), normalizes into
  the identity tuple, dedupes, fetches entity state, reconciles. All
  the NetSapiens-knowledge work lives here, sourced from
  `NETSAPIENS_API_SPEC.md` per the § 6 discipline.

The receiver endpoint is small and dumb on purpose. Anything that
requires knowing what NetSapiens means by `target-object` or how an
`Auditlog` row maps to an entity fetch is the engine's job, not the
receiver's. This keeps the FastAPI surface free of NetSapiens-specific
logic and keeps the engine independently testable.

### 12.1 Endpoint topology

**Single receiver endpoint, not per-tenant routing.**

```
POST /webhooks/netsapiens/{subscription_id}
```

The `subscription_id` is the identifier returned by NetSapiens at
subscription registration time (the `Subscription` resource id; § 8.1).
It's the URL component that lets the receiver resolve incoming events
back to the `(tenant_id, host)` pair the subscription was registered
for, and from there to the credentials needed for any subsequent
engine-side calls.

Rejected alternative: per-tenant routing (e.g.,
`/webhooks/netsapiens/{tenant_slug}`). This would require URL
generation to know tenant slugs at subscription-registration time,
which is fine, but offers no benefit over subscription-id routing
since the subscription is already the natural identity for a webhook
stream. Subscription-id routing also degrades gracefully — if a
subscription is unknown (revoked, never created, malformed URL), the
receiver returns 404 without leaking tenant existence.

A subscription registry lives in a new table (`webhook_subscriptions`,
to be defined in `DATA_MODEL.md` § 2.x during Phase 2) recording
`(subscription_id, tenant_id, host, expires_at, hmac_secret_encrypted,
status, created_at, updated_at)`. The receiver looks up the
subscription record on every request to recover tenant and HMAC secret
before validation can proceed. The HMAC secret is encrypted at rest
using the same KMS envelope pattern as `platform_credentials`
(see § 4 of this document).

### 12.2 HMAC validation

HMAC validation is implemented as a **route-level FastAPI dependency**,
not global middleware:

```
@router.post("/webhooks/netsapiens/{subscription_id}",
             dependencies=[Depends(validate_netsapiens_webhook_hmac)])
async def receive(...): ...
```

Global middleware was rejected because it would intercept all `/api/*`
calls (which have their own JWT auth via a different path) and add a
no-op cost to every request. A route-level dependency scoped to the
webhook router applies the check exactly where it matters.

The dependency reads the subscription record (via the path parameter),
decrypts the HMAC secret, recomputes the signature over the request
body, and compares against the header value supplied by NetSapiens.
Header name, algorithm, and signed-content rules are Phase 2
verification items per § 8.3 — the dependency reads its configuration
from `app.core.webhooks` constants set during Phase 2 once the live
cluster has been probed.

A failed HMAC validation returns 401 with no body. The structured log
emitted at failure records the source IP, subscription_id, and reason
(missing header, bad signature, unknown subscription) — see § 12.7.
Validation failures also enqueue to the DLQ (§ 12.5) for operator
review; the body is preserved alongside the failure reason.

### 12.3 Queue and worker integration

The receiver enqueues onto a dedicated Celery queue
(`webhook_events`) distinct from migration-job queues. Separation
matters because:

- Webhook event processing must not starve behind long-running
  migration jobs
- A misbehaving event handler must not back up migration work
- Operators tuning worker concurrency want independent dials

The enqueued task is `app.engine.tasks.process_netsapiens_event` and
its payload is the minimum needed for the engine to do its work:

```
{
  "subscription_id": ...,
  "tenant_id": ...,
  "host": ...,
  "received_at": ...,         # server time at enqueue
  "raw_payload": ...,         # the original request body, intact
  "correlation_id": ...,      # see § 12.7
}
```

The receiver does **not** parse `raw_payload` into the `Auditlog`
schema before enqueueing. Parsing is the engine's job and is done
inside the task. Keeping the receiver schema-free means a future
change to the `Auditlog` shape (or a webhook envelope wrapping it,
per the Phase 2 verification item in § 8.3) does not require
redeploying the receiver.

The receiver returns 2xx as soon as the Redis enqueue confirms.
Target end-to-end latency is under 100ms per § 8.5; the
receive-to-enqueue path has no I/O beyond the subscription lookup
(which is cached) and the enqueue itself.

Tenant context for the worker. `current_tenant_id_var` (the ContextVar
established in Phase 1.1) does not survive task boundaries
automatically. The task entrypoint sets the ContextVar from the
`tenant_id` field of its payload, inside the same try/finally
discipline used by `get_current_user`. All engine code called from
the task transparently sees the correct tenant context.

### 12.4 Idempotency

A Redis store keyed `webhook:idempotency:{event_id}` records each
event the moment it's enqueued. The task entrypoint checks this
key before any processing; if present, the task is acknowledged
and exits without re-processing.

Event ID derivation depends on the Phase 2 verification outcome
from § 8.3:

- **Platform-provided** — use the field NetSapiens emits in the
  payload (likely an event-envelope ID; possibly the `Auditlog`
  row identifier; verify against a live cluster)
- **Receiver-derived** — if NetSapiens emits no stable identifier,
  derive one as a SHA-256 hash over
  `(target-host, target-domain, target-object, target-user,
  timestamp-datetime)` per § 8.3

The store's TTL is the source platform's retry budget plus margin —
defaulting to 24 hours, calibrated during Phase 2 once retry semantics
are known. A TTL shorter than the retry budget allows duplicates
through; a TTL much longer than retry budget wastes Redis memory.

Idempotency check happens at the task entrypoint, not at the
receiver. Reasoning: an event the receiver has already enqueued but
the worker has not yet processed must dedupe correctly even though
no Redis key has been written yet by the worker. Performing the
check after enqueue, inside the worker, makes the dedupe layer
authoritative regardless of receiver-side caching.

### 12.5 Dead-letter queue

DLQ is implemented as a separate Celery queue (`webhook_dlq`) with a
dedicated consumer that logs to structured output and emits an alert
metric, but does no automatic remediation. Three event categories
land in the DLQ:

- **Validation failures** at the receiver (bad HMAC, unknown
  subscription, malformed request)
- **Parse failures** in the engine task (raw payload does not match
  any known `Auditlog` schema variant after Phase 2 verification)
- **Processing failures past retry budget** — the task's normal
  Celery retry mechanism handles transient errors with exponential
  backoff; only events that exhaust the retry budget (default 5
  attempts) reach the DLQ

Each DLQ record carries the original payload, the subscription_id,
the failure category, the failure reason, the timestamp of original
receive, and the correlation ID. Operator review surface — a UI for
inspecting and re-driving DLQ records — is Phase 2 work; the queue
infrastructure is Phase 2 alongside the receiver itself.

A DLQ with no monitor is equivalent to silently dropping events per
§ 8.5. The alert metric on DLQ enqueue feeds the same operator
dashboard described in § 11.5; sustained DLQ accumulation triggers
an operator-visible alert.

### 12.6 Renewal scheduler

A Celery beat task `app.engine.tasks.renew_expiring_subscriptions`
runs hourly. Its work:

1. Query `webhook_subscriptions` for active subscriptions with
   `expires_at` within the renewal margin (configured via env;
   starting default per § 8.5 is renewing when 25% of lifetime
   remains, revisited in Phase 2 against observed lifetimes)
2. For each, issue the POST-409-PUT subscription registration call
   to NetSapiens per § 8.1
3. On success, update `expires_at` and emit a renewal-success log
4. On failure past the renewal-retry budget, enqueue to the DLQ
   and emit a renewal-failure alert

**Renewal mechanism specifics — Phase 2 verification.** Whether to PUT
directly on the existing subscription resource (most natural for an
update operation), or to re-POST through the POST-409-PUT registration
flow (which would conflict and resolve to PUT, slightly wasteful) — is
a Phase 2 verification item from § 8.3. The receiver design supports
either approach without modification; the renewal task's
NetSapiens-side call is a single helper invocation either way, and the
helper's internal implementation is the part that changes once
verification settles which call shape the platform actually accepts.

Renewal failures are operationally severe: a subscription that
expires before renewal opens a gap that must be recovered via
`/auditlog` polling per § 8.4. Sustained renewal failures (more
than a configurable threshold per host within a configurable
window) should trip an alert prominent enough that operators
respond before any subscription actually expires.

The renewal task runs hourly rather than continuously because
subscription lifetimes are measured in days (estimated; Phase 2
verification item from § 8.3). Hourly granularity is sufficient
margin for any plausible lifetime and keeps the task volume low
even at scale.

### 12.7 Observability

Structured logs and metrics emit at every stage of the webhook
pipeline. Per § 11.5's discipline, the principle is that operators
must answer "is the webhook pipeline healthy?" from dashboards alone,
without reading request logs.

Structured log fields include at minimum: subscription_id, tenant_id,
host, correlation_id, outcome (received / validated / enqueued /
deduped / processed / DLQ'd / renewal-issued / renewal-failed),
and duration of each stage. The correlation ID is generated at the
receiver, passed to the worker via the task payload, and propagated
through the § 6.17 sync pipeline so a single ID traces an event
end-to-end.

Metrics emit on:

- Receive rate per subscription
- HMAC validation outcomes (pass / fail by reason)
- Enqueue latency p50/p95
- Worker processing latency p50/p95
- Dedupe rate (duplicates as percentage of receives)
- DLQ enqueue rate by category
- Renewal success rate per host
- Subscription health (count active, count approaching expiry,
  count expired-without-renewal)

Specific metric names and label cardinality are Phase 2 calibration
items per § 11.5 — the same Prometheus/Grafana convention questions
apply here.

The webhook pipeline is the only mechanism keeping ongoing sync
current; degradation here means migrations are operating against
stale state. Making that visible at the dashboard layer is
non-optional infrastructure, not a Phase 2 nice-to-have. Build it
alongside the receiver, not after.
