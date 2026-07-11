# NetSapiens Migration Tool — Data Model

**Document version:** 1.0 (Phase 1 brief)
**Database:** PostgreSQL 16
**Migrations tool:** Alembic
**Companion docs:** `PRODUCT_SPEC.md`, `ARCHITECTURE.md`, `NETSAPIENS_API_SPEC.md`

---

## 1. Conventions

- All primary keys are `UUID` (PostgreSQL `gen_random_uuid()`).
- All timestamp columns are `TIMESTAMPTZ` with `DEFAULT now()`. Soft-delete via `deleted_at TIMESTAMPTZ NULL`.
- All tenant-scoped tables include `tenant_id UUID NOT NULL REFERENCES tenants(id)`.
- All tables have `created_at` and `updated_at`. `updated_at` is maintained by a trigger.
- Enum-like columns use Postgres `ENUM` types or `TEXT CHECK (value IN (...))`. Prefer ENUMs for stable sets, TEXT CHECK for sets that may grow.
- Foreign key actions: `ON DELETE RESTRICT` by default. Cascading deletes only where explicitly noted.
- JSON columns use `JSONB`, not `JSON`.
- Encrypted fields are `BYTEA` and named with `_encrypted` suffix; their corresponding decryption metadata is in a sibling field or row.

---

## 2. Tables

### 2.1 `tenants`

The workspace for one client.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `name` | TEXT NOT NULL | Display name, e.g., "Acme Telecom" |
| `slug` | TEXT NOT NULL UNIQUE | URL-safe identifier, e.g., `acme-telecom` |
| `status` | tenant_status NOT NULL DEFAULT 'active' | enum: `active`, `suspended`, `archived` |
| `plan` | TEXT NOT NULL DEFAULT 'standard' | placeholder for billing tier (Phase 2+) |
| `default_user_password` | TEXT NOT NULL DEFAULT 'Welcome1' | Password set on every migrated end-user account during Phase 3 migrations. Stored plaintext — see `PRODUCT_SPEC.md` for the design rationale. Tenant-configurable via the tenant settings screen (Phase 1.4d). |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |
| `deleted_at` | TIMESTAMPTZ NULL | |

Indexes: `slug` unique, `status`.

### 2.2 `users`

A login account. Linked to Auth0/Clerk via `external_id`.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NULL REFERENCES tenants(id) | NULL for `uponai_admin` users |
| `external_id` | TEXT NOT NULL UNIQUE | Auth0/Clerk user ID |
| `email` | TEXT NOT NULL UNIQUE (lower) | |
| `name` | TEXT NOT NULL | |
| `role` | user_role NOT NULL | enum: `uponai_admin`, `tenant_user` |
| `last_login_at` | TIMESTAMPTZ NULL | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |
| `deleted_at` | TIMESTAMPTZ NULL | |

Constraints:
- If `role = 'uponai_admin'`, `tenant_id` IS NULL.
- If `role = 'tenant_user'`, `tenant_id` IS NOT NULL.

Indexes: `external_id` unique, `email` unique (case-insensitive), `tenant_id`.

### 2.3 `invitations`

An admin-sent email invite to create a tenant + user.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `email` | TEXT NOT NULL | Invitee's email |
| `tenant_name` | TEXT NOT NULL | Pre-filled tenant display name |
| `inviter_user_id` | UUID NOT NULL REFERENCES users(id) | Admin who sent it |
| `token_hash` | TEXT NOT NULL UNIQUE | SHA-256 of the single-use token; raw token never stored |
| `status` | invitation_status NOT NULL DEFAULT 'pending' | enum: `pending`, `accepted`, `expired`, `revoked` |
| `expires_at` | TIMESTAMPTZ NOT NULL | Default: `now() + interval '7 days'` |
| `accepted_at` | TIMESTAMPTZ NULL | |
| `accepted_by_user_id` | UUID NULL REFERENCES users(id) | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

Indexes: `token_hash` unique, `email`, `status`, `expires_at`.

### 2.4 `platform_credentials`

Encrypted NetSapiens API credentials, scoped per tenant. Each tenant typically has one source and one destination row; the model allows more for clients managing multiple migrations.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE | |
| `label` | TEXT NOT NULL | Human label, e.g., "Old Viirtue platform" |
| `role` | credential_role NOT NULL | enum: `source`, `destination` |
| `base_url` | TEXT NOT NULL | NetSapiens platform base URL |
| `auth_method` | TEXT NOT NULL | e.g., `oauth2_password_grant`, `api_key` |
| `encrypted_dek` | BYTEA NOT NULL | KMS-encrypted data encryption key |
| `encrypted_payload` | BYTEA NOT NULL | AES-GCM ciphertext of credential JSON |
| `iv` | BYTEA NOT NULL | AES-GCM initialization vector |
| `auth_tag` | BYTEA NOT NULL | AES-GCM authentication tag |
| `last_validated_at` | TIMESTAMPTZ NULL | Last time we successfully called a probe endpoint |
| `last_validation_error` | TEXT NULL | Last error message if validation failed |
| `rate_limit_rps` | INTEGER NULL | Per-credential rate limit override (requests per second). Null = use system default from env config. Enforcement keys on host derived from `base_url`, not per-credential — see `NETSAPIENS_API_SPEC.md` § 5.4 for bucket semantics and minimum-wins conflict resolution. |
| `rate_limit_burst` | INTEGER NULL | Per-credential burst capacity override (token bucket capacity). Null = use system default (typically `2 × rate_limit_rps`). Same per-host enforcement as `rate_limit_rps` — see § 5.4. |
| `created_by_user_id` | UUID NOT NULL REFERENCES users(id) | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |
| `deleted_at` | TIMESTAMPTZ NULL | Set when client deletes; encrypted blobs are zeroed at deletion |

Indexes: `tenant_id`, `(tenant_id, role)`.

Constraints: `CHECK (rate_limit_rps IS NULL OR rate_limit_rps > 0)`, `CHECK (rate_limit_burst IS NULL OR rate_limit_burst > 0)`. Negative or zero values are nonsensical for a rate limiter; the DB-level checks defend against bad inserts that the application layer might miss.

`rate_limit_rps` and `rate_limit_burst` configure the outbound rate limiter for calls against this credential's destination (or source) host. Configuration is stored per credential row; the token bucket itself is keyed on the host derived from `base_url`, so multiple credentials pointing at the same host share one bucket with effective rate equal to the minimum of all configured values. When all configured values for a given host are null, the bucket uses the system default from env config. See `NETSAPIENS_API_SPEC.md` § 5.4 for full protocol semantics; `ARCHITECTURE.md` § 11 for implementation.

### 2.5 `domain_mappings`

A client's mapping of one source domain to one destination domain, including postscript handling.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE | |
| `source_domain` | TEXT NOT NULL | e.g., `acme.example.com` |
| `destination_domain` | TEXT NOT NULL | e.g., `acme.uponai-voip.com` |
| `same_domain_name` | BOOLEAN NOT NULL | Convenience: client's "yes/no" answer; if true, src == dst |
| `postscript_strategy` | postscript_strategy NOT NULL | enum: `keep`, `override` |
| `source_postscript` | TEXT NULL | e.g., `.mv` |
| `destination_postscript` | TEXT NULL | e.g., `.myvoip`. Required if strategy=`override` |
| `notes` | TEXT NULL | Client free-text |
| `created_by_user_id` | UUID NOT NULL REFERENCES users(id) | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |
| `deleted_at` | TIMESTAMPTZ NULL | |

Constraint: if `postscript_strategy = 'override'`, `destination_postscript` IS NOT NULL.

Indexes: `tenant_id`, `(tenant_id, source_domain)` unique on non-deleted rows.

### 2.6 `migrations`

One migration run for one domain. Single-domain mode = one row. Bulk mode = N rows tied via `bulk_batch_id`.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT | |
| `domain_mapping_id` | UUID NOT NULL REFERENCES domain_mappings(id) | |
| `source_credentials_id` | UUID NOT NULL REFERENCES platform_credentials(id) | Snapshotted at start |
| `destination_credentials_id` | UUID NOT NULL REFERENCES platform_credentials(id) | Snapshotted at start |
| `bulk_batch_id` | UUID NULL | Same UUID across migrations launched in one bulk action |
| `mode` | migration_mode NOT NULL | enum: `single`, `bulk_member` |
| `status` | migration_status NOT NULL DEFAULT 'created' | enum: `created`, `preflight_running`, `preflight_passed`, `preflight_failed`, `dryrun_running`, `dryrun_completed`, `dryrun_approved`, `committing`, `committed`, `paused`, `failed`, `aborted`, `archived` |
| `preflight_result_id` | UUID NULL REFERENCES preflight_results(id) | |
| `dryrun_report_id` | UUID NULL REFERENCES dryrun_reports(id) | |
| `dryrun_approved_at` | TIMESTAMPTZ NULL | Required to be NOT NULL before commit |
| `dryrun_approved_by_user_id` | UUID NULL REFERENCES users(id) | |
| `commit_started_at` | TIMESTAMPTZ NULL | |
| `commit_completed_at` | TIMESTAMPTZ NULL | |
| `commit_summary` | JSONB NULL | Counts: created, updated, skipped, failed per entity type |
| `report_s3_key` | TEXT NULL | S3 path to JSON+PDF report |
| `error_summary` | TEXT NULL | Last fatal error if status=`failed` |
| `created_by_user_id` | UUID NOT NULL REFERENCES users(id) | |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

Indexes: `tenant_id`, `(tenant_id, status)`, `bulk_batch_id`.

### 2.7 `migration_jobs`

Celery task tracking. Separated from `migrations` so we can have multiple jobs per migration (e.g., a retry after a checkpoint resume).

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `migration_id` | UUID NOT NULL REFERENCES migrations(id) ON DELETE CASCADE | |
| `tenant_id` | UUID NOT NULL REFERENCES tenants(id) | Denormalized for query speed |
| `kind` | job_kind NOT NULL | enum: `preflight`, `dryrun`, `commit` |
| `celery_task_id` | TEXT UNIQUE | |
| `status` | job_status NOT NULL DEFAULT 'queued' | enum: `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `started_at` | TIMESTAMPTZ NULL | |
| `finished_at` | TIMESTAMPTZ NULL | |
| `worker_id` | TEXT NULL | Hostname/task-arn of the worker that picked it up |
| `error_message` | TEXT NULL | |
| `error_traceback` | TEXT NULL | |
| `attempt_number` | INT NOT NULL DEFAULT 1 | Incremented on retries |
| `created_at` | TIMESTAMPTZ | |
| `updated_at` | TIMESTAMPTZ | |

Indexes: `migration_id`, `celery_task_id` unique, `(tenant_id, status)`.

### 2.8 `preflight_results`

The output of a pre-flight check.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `migration_id` | UUID NOT NULL REFERENCES migrations(id) ON DELETE CASCADE | |
| `tenant_id` | UUID NOT NULL | Denormalized |
| `overall_status` | preflight_status NOT NULL | enum: `pass`, `warn`, `block` |
| `source_counts` | JSONB NOT NULL | `{ "users": 47, "devices": 52, ... }` |
| `destination_counts` | JSONB NOT NULL | Capacity / existing-data summary |
| `findings` | JSONB NOT NULL | Array of `{level: 'info'|'warn'|'block', code, message, details}` |
| `created_at` | TIMESTAMPTZ | |

Indexes: `migration_id`, `tenant_id`.

### 2.9 `dryrun_reports`

The output of a dry-run.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `migration_id` | UUID NOT NULL REFERENCES migrations(id) ON DELETE CASCADE | |
| `tenant_id` | UUID NOT NULL | Denormalized |
| `entity_summary` | JSONB NOT NULL | Per-entity counts: would_create, would_update, would_skip |
| `conflicts` | JSONB NOT NULL | Array of conflicts/warnings detected |
| `s3_key` | TEXT NOT NULL | Path in reports bucket to full diff JSON |
| `started_at` | TIMESTAMPTZ NOT NULL | |
| `completed_at` | TIMESTAMPTZ NOT NULL | |
| `created_at` | TIMESTAMPTZ | |

Indexes: `migration_id`, `tenant_id`.

### 2.10 `entity_checkpoints`

Per-entity record of work completed during a commit. Powers checkpoint resume.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `migration_id` | UUID NOT NULL REFERENCES migrations(id) ON DELETE CASCADE | |
| `tenant_id` | UUID NOT NULL | Denormalized |
| `entity_type` | TEXT NOT NULL | e.g., `user`, `device`, `answer_rule` |
| `source_entity_id` | TEXT NOT NULL | The ID/key on the source platform |
| `destination_entity_id` | TEXT NULL | The ID/key on the destination if successfully created |
| `action` | checkpoint_action NOT NULL | enum: `created`, `updated`, `skipped`, `failed` |
| `request_payload` | JSONB NULL | Final transformed payload sent to destination (scrubbed of SIP password) |
| `response_payload` | JSONB NULL | Destination response (scrubbed) |
| `error_message` | TEXT NULL | If action=`failed` |
| `created_at` | TIMESTAMPTZ | |

Indexes: `migration_id`, `(migration_id, entity_type, source_entity_id)` unique, `(migration_id, action)`.

**SIP password scrubbing rule:** the `auth_password` field is hashed (sha256 of `{salt}{value}`) before storage in `request_payload` so we have evidence of what was sent without storing the live password in our DB. The salt is per-migration, stored in `migrations.commit_summary`.

### 2.11 `audit_log`

Immutable, append-only record of every meaningful action.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NULL REFERENCES tenants(id) | NULL for platform-level events (e.g., admin login) |
| `actor_user_id` | UUID NULL REFERENCES users(id) | NULL for system-generated events |
| `actor_role` | TEXT NULL | Snapshot of actor's role at the time |
| `action` | TEXT NOT NULL | e.g., `migration.commit_started`, `credentials.deleted` |
| `target_type` | TEXT NULL | e.g., `migration`, `credentials`, `user` |
| `target_id` | UUID NULL | |
| `before_value` | JSONB NULL | Pre-change snapshot (for updates) |
| `after_value` | JSONB NULL | Post-change snapshot |
| `metadata` | JSONB NOT NULL DEFAULT '{}' | Free-form context |
| `ip_address` | INET NULL | |
| `user_agent` | TEXT NULL | |
| `created_at` | TIMESTAMPTZ NOT NULL DEFAULT now() | |

Constraints: no `UPDATE` or `DELETE` allowed on this table — enforced via Postgres trigger or revoked grants on the application role.

Indexes: `tenant_id`, `actor_user_id`, `action`, `created_at` BRIN, `(tenant_id, created_at DESC)`.

### 2.12 `notifications`

In-app notifications.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `tenant_id` | UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE | |
| `user_id` | UUID NULL REFERENCES users(id) | NULL = visible to all users in tenant |
| `kind` | TEXT NOT NULL | e.g., `migration.preflight_completed`, `migration.commit_failed` |
| `title` | TEXT NOT NULL | |
| `body` | TEXT NULL | |
| `severity` | TEXT NOT NULL DEFAULT 'info' | `info`, `success`, `warning`, `error` |
| `link` | TEXT NULL | In-app deep-link to relevant page |
| `read_at` | TIMESTAMPTZ NULL | |
| `created_at` | TIMESTAMPTZ | |

Indexes: `(tenant_id, user_id, read_at)`, `created_at`.

---

## 3. Enum types

```sql
CREATE TYPE tenant_status AS ENUM ('active', 'suspended', 'archived');
CREATE TYPE user_role AS ENUM ('uponai_admin', 'tenant_user');
CREATE TYPE invitation_status AS ENUM ('pending', 'accepted', 'expired', 'revoked');
CREATE TYPE credential_role AS ENUM ('source', 'destination');
CREATE TYPE postscript_strategy AS ENUM ('keep', 'override');
CREATE TYPE migration_mode AS ENUM ('single', 'bulk_member');
CREATE TYPE migration_status AS ENUM (
  'created', 'preflight_running', 'preflight_passed', 'preflight_failed',
  'dryrun_running', 'dryrun_completed', 'dryrun_approved',
  'committing', 'committed', 'paused', 'failed', 'aborted', 'archived'
);
CREATE TYPE job_kind AS ENUM ('preflight', 'dryrun', 'commit');
CREATE TYPE job_status AS ENUM ('queued', 'running', 'succeeded', 'failed', 'cancelled');
CREATE TYPE preflight_status AS ENUM ('pass', 'warn', 'block');
CREATE TYPE checkpoint_action AS ENUM ('created', 'updated', 'skipped', 'failed');
```

---

## 4. Relationships overview

```
tenants 1───* users
tenants 1───* invitations  (via inviter_user_id back to users)
tenants 1───* platform_credentials
tenants 1───* domain_mappings
tenants 1───* migrations
tenants 1───* notifications
tenants 1───* audit_log

domain_mappings 1───* migrations
platform_credentials 1───* migrations  (twice: source + destination)

migrations 1───* migration_jobs
migrations 1───1 preflight_results  (latest)
migrations 1───1 dryrun_reports     (latest)
migrations 1───* entity_checkpoints
```

---

## 5. Migration order (Alembic revisions)

Initial schema split into a few revisions for review-ability:
1. `001_init_tenancy` — tenants, users, invitations, role enums
2. `002_credentials_and_mappings` — platform_credentials, domain_mappings
3. `003_migrations_core` — migrations, migration_jobs, status enums
4. `004_preflight_dryrun_checkpoints` — preflight_results, dryrun_reports, entity_checkpoints
5. `005_audit_and_notifications` — audit_log (with no-update/delete trigger), notifications

---

## 6. Things deliberately not in Phase 1

- **Billing tables** (subscriptions, invoices, payment methods) — Phase 2, Stripe-driven
- **Multi-user-per-tenant model** — schema supports it now (`users.tenant_id`), but invitation flow doesn't yet
- **API tokens for tenants** (programmatic access) — Phase 4+
- **Migration scheduling** — Phase 4+
- **Email notification preferences** — Phase 5

---

## 7. Things to watch when implementing

- **`audit_log` immutability:** enforce at the database level, not just the application. A Postgres rule or trigger that raises on UPDATE/DELETE is the right answer.
- **Tenant scoping:** the SQLAlchemy session must be configured to inject `tenant_id` filters automatically on every tenant-scoped table. Tests should confirm a query without `tenant_id` raises in dev/test mode.
- **Encrypted credential lifecycle:** when a tenant deletes credentials, the encrypted blob and DEK must be overwritten/nulled before the row is soft-deleted. Add a unit test that confirms post-deletion the row contains no recoverable bytes.
- **Soft-delete on domain mappings:** the unique index on `(tenant_id, source_domain)` should include a `WHERE deleted_at IS NULL` clause so a client can re-create a deleted mapping.
- **Checkpoints on retry:** the unique index on `(migration_id, entity_type, source_entity_id)` is what makes resume safe. Don't drop it.
- **JSONB schema discipline:** for `findings`, `conflicts`, `entity_summary`, etc., document the JSON shape in Pydantic models. Don't let JSONB become a dumping ground.
- **Time zones:** all timestamps `TIMESTAMPTZ`. Front-end converts to user's local time. Never store naive timestamps.
