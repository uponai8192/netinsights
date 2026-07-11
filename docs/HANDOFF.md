# HANDOFF

Cross-phase context, architectural decisions, and unresolved questions worth
banking across compactions / new sessions / new contributors. PROJECT_ROADMAP.md
is the canonical phase-status log; HANDOFF.md is the diary.

## Phase 3-MVP — NetSapiens v2 Domain Migration

### What shipped

Single-domain end-to-end migration writer. Viirtue → Atlantech
(NetSapiens v2 → NetSapiens v2). All 14 WRITE_ORDER entity types.
Live-verified against `abcrefrigeration.com` →
`abcrefrigeration.com.myvoip` — 27.2s end-to-end, 0 failures
(migration_run `beee0b34-a5cf-4e5e-b267-4bf26cac5b1b`).

CLI:

```
cd apps/api
uv run python scripts/migrate_domain.py \
  --tenant-id <UUID> \
  --preflight-run-id <UUID> \
  [--dry-run]
```

Operator workflow (per D12):
  1. Run preflight (existing Phase 2 path) → a `preflight_run`.
  2. Review the preflight report.
  3. Run the migration CLI with `--preflight-run-id` from step 1.
  4. Review the CLI report output + `migration_runs.report` JSONB.

### Architecture decisions (locked)

Per `apps/api/scripts/phase3_mvp_plan_section1.md` (gitignored):
  - D1: per-entity writer modules under `app/services/migration/`.
  - D2: `migration_runs` table (`preflight_run_id` NOT NULL FK).
  - D3: `migration_id_mapping` — UNIQUE (run, type, source_id).
  - D4: read-first idempotency per entity.
  - D5: 14-step topological write order.
  - D6: audio re-fetched lazily at write time (`file_access_url`
    is session-scoped).
  - D7: `poll_until_queryable` (largely superseded by
    `synchronous=yes`).
  - D8: validation-count report in `migration_runs.report` JSONB.
  - D9: CLI `migrate_domain.py`.
  - D10: fail-fast, no automatic retry.
  - D11: tenant ContextVar propagation.
  - D12: source data read from captured `preflight_*` ORM tables,
    NOT a live re-read (exception: audio binaries, D6).

### NetSapiens v2 empirical findings (critical for future migrations)

1. **createdomain** requires `domain` + `reseller`. `reseller="~"`
   resolves against a reseller-scoped OAuth credential.
   `synchronous=yes` → 200-sync vs the 202-async default.

   **Domain config — LOCKED.** `createdomain` carries only
   domain/reseller/description; the captured config never persists
   via create. `write_domain` therefore `PUT`s `_DOMAIN_FIELDS`
   (dial-policy, time-zone, language-token, recording-configuration,
   STIR, music-on-hold, voicemail, …) and re-reads to verify — on
   both the create and the pre-existing path (`patched_exists`).
   **Caller-ID + area-code are inherit-only:** `PUT /domains/{d}`
   returns 2xx but does not persist `caller-id-name`,
   `caller-id-number`, `caller-id-number-emergency`, or `area-code`
   in *any* field-name form (probe-confirmed — kebab/snake/camel; a
   `description` control PUT proved the endpoint itself works). The
   `[*]` value is the reseller-inherit sentinel. These four are
   surfaced as a non-fatal `MANUAL ACTION` report warning
   (`domain_manual_action_warning`), never written. Per-user
   caller-ID *is* migrated by `write_user`. Reseller-policy
   (`limits-max-*`), mail infra (`email-send-*`), and identity
   (`reseller`/`dial-plan`) are excluded by design.

2. **Domain creation auto-creates the in-domain `dial_plan`**
   (named to match the domain); `dial-policy` lands on a platform
   default. `write_dial_plan` read-first correctly skips the
   auto-created plan. (No domain-subscriber user is auto-created —
   the Step 4 recon found 0 users on the fresh domain.)

3. **Queue-user creation auto-creates the `call_queue`** record —
   but *bare*, carrying platform-default dispatch/timeout/acceptance
   config, not the source's. `write_call_queue` no longer skips it:
   on an existing queue it `PUT`s the captured source config
   (`_QUEUE_FIELDS`) and re-reads to confirm every field converged —
   `patched_exists`. A field that does not persist raises with a
   `MANUAL ACTION` message (explicit, never a silent gap). Parks
   (`dispatch-type="-"`) round-trip through the same PUT path.

4. **Device auto-provisioning + ghost handling.** A per-user device
   auto-provisions (`{ext}c`) — invisible to the device list/detail
   GETs, surfacing only as a 409 on create. **RESOLVED (Approach D):**
   probes confirmed the ghost IS `DELETE`-addressable even while
   GET-invisible. `write_device` on 409 now DELETEs the ghost and
   re-POSTs a real device with the source MAC, model, and **decrypted**
   SIP registration password bound (`decrypt_row_fields` over the
   per-row DEK envelope).

   **Device config — LOCKED.** `write_device` now `PUT`s the settable
   device config (`_DEVICE_FIELDS` — MAC, model, line, transport,
   SRTP, `caller-id-number-emergency`) and re-reads to verify every
   field, on both the create and the pre-existing path
   (`patched_exists`). Recon: device-level `caller-id-number-emergency`
   was the one real fidelity gap (it landed as the `[*]` inherit
   sentinel) and **is** PUT-settable at the device level — unlike the
   *domain*-level one. `emergency-address-id` is NOT migrated — a
   platform-specific id; the destination device resolves E911 to the
   correct address via user-level inheritance. Behaviour toggles
   (`device-push-enabled` et al.) are excluded — not a real gap for
   abc, and `device-push-enabled` is **not reliably PUT-settable** (a
   live PUT of `no` does not persist). Captured endpoints that are not
   physical phones (mobile-app / softphone / ghost / unknown) are
   filtered upstream and surfaced via `device_skip_warning` in the
   report — never a silent skip. Live-verified on abc: 3 devices
   `patched`, `caller-id-number-emergency` `[*]`→`6107606020`.

5. **Default answer rule** auto-creates per user (the `"*"` rule).
   **RESOLVED:** when `write_answer_rule`'s read-first matches a
   pre-existing rule, it `PUT`s
   `/users/{ext}/answerrules/{time-frame}` with the source field
   values (`enabled`, `is-active`, the action sub-objects) rather
   than leaving the auto-created defaults — outcome `patched_exists`.
   Live-verified: abc user 221's `"*"` rule is now `enabled="no"`
   (its source state), not the destination default `"yes"`.

6. **Auto attendant — LOCKED PORTAL CONTRACT.** The v2 REST API
   migrates the AA *shell + audio* but **silently drops the keypad
   menu tier**. The menu is written by replaying the destination
   portal's CakePHP "Attendant Designer" form
   (`app/services/migration/aa_portal_writer.py`). This contract was
   established empirically across many live probes — treat it as
   load-bearing; do not "simplify" it without re-probing.

   - `createautoattendant` (v2 API) creates the AA shell and the
     destination assigns its own `starting-prompt` id (e.g.
     `Prompt_100`, not the source's `Prompt_200001`). Idempotency
     list-matches on the backing `system-aa` user, which must be
     created explicitly.
   - **Audio is preserved** via a separate base64 greeting upload to
     the AA user (`_upload_greeting`, D6 live re-fetch). The v2 API
     `auto-attendant` POST/PUT does *not* carry the menu.
   - **Menu button persistence requires the portal designer POST** —
     `POST /portal/attendants/edit`. The v2 API drops the tier on
     POST *and* PUT (confirmed across 3 payload shapes).
   - **`application_*` hidden fields are REQUIRED, not UI-only.** A
     button-only payload returns `{"status":200,"message":"Saved N
     changes."}` but persists *nothing*.
   - **`application_*` values are portal-assigned per AA** — they must
     be harvested live from the designer form
     (`_harvest_application_fields`), never guessed or hardcoded.
   - **Save target is `POST /portal/attendants/edit`** (returns the
     `{"status","message"}` JSON). The form's own action URL,
     `/portal/attendants/edit/{user}@{domain}/{prompt}`, only
     *re-renders* the designer — it is the GET/harvest URL, **not**
     the save target.
   - **Portal login is `POST /portal/login/login`** with fields
     `data[Login][username]` / `data[Login][password]` (+ `_method`,
     `vendor`, `id_token`) — not `/portal/users/login`.
   - **Reseller sessions are domain-agnostic** — must be scoped to the
     destination domain via `GET /portal/domains/manage/{domain}`
     before any `/portal/attendants/*` call, or it bounces to
     `/portal/home`.
   - **A "Saved N changes" JSON is NOT proof.** Verification must
     re-read the designer form (or the v2 API `auto-attendant` tree).
     `write_aa_menu` does this read-back and raises if any assigned
     digit has no routing after the save.
   - Credentials: `ATLANTECH_PORTAL_PASSWORD` env var (never
     hardcoded). Unset → menu write is skipped and the migration
     report carries `PORTAL_UNCONFIGURED_WARNING` with the manual
     follow-up.
   - **Single-tier only.** The capture layer fully models nested
     menu trees (`PreflightAutoAttendantMenuNode` self-FK), but the
     portal writer persists exactly one tier. The portal's nested-
     tier (`tier_2_*`) field contract is **unverified** — no nested
     AA fixture exists to probe it. `write_auto_attendant` therefore
     **raises early** (`_has_nested_tiers`) on any captured AA with
     a sub-tier: a loud `MANUAL ACTION` failure, never a silent
     flatten/drop. Recursive support stays deferred until a real
     multi-level AA is available to probe + live-verify.

7. **DELETE returns 202 async** — verify clean via a follow-up
   GET → 404.

8. **Admin-write classifier behavior.** Claude Code's auto-mode
   classifier blocks UPDATE/DELETE to shared-state external systems
   (the destination platform, the `domain_mappings` table) even
   with explicit chat consent. Linking
   `domain_mappings.destination_credential_id` originally required a
   manual psql UPDATE. **RESOLVED:** `PATCH /api/mappings/{id}` now
   accepts `destination_credential_id` (validated: exists, same
   tenant, not deleted, `role='destination'`) — no more manual psql
   for credential linking.

9. **Celery 5.6 task introspection** (Phase 2-v): `@task(bind=True)`
   does not surface `bind` as a direct attribute — inspect
   `signature(task.run.__func__).parameters` (a leading `self`
   confirms `bind=True`).

10. **Alembic `revision_id` max 32 chars** — enforced by a
    pre-commit hook.

11. **psql** connections need an explicit `-p 5433` — the default
    5432 connects to the wrong database.

12. **Portal login password is not auto-set on user create.**
    `createuser` does not accept `login-password`. `write_user`
    sets it via a `PUT /users/{ext}` after create (and on the
    skipped-exists re-run path) — `_DEFAULT_PORTAL_PASSWORD =
    "Welcome1"`, a configurable constant in `user.py`. Inform
    customers of the temp password; instruct them to change it on
    first login.

### Known gaps / deferred work

  - Phase 2-v Steps 6-14 — **shipped in-tree** (commits 6f15284,
    601b411, 9b609ae). Prod end-to-end verification is the smoke
    checklist below; until that's run on a real customer preflight,
    treat the async path as "code-complete, prod-unverified."
  - Phase 2-vi (frontend portal) — **core flow shipped** (commits
    780a742, 98ab4c2, 8758d48, fff4306): source-domain picker,
    default-mapping rule, per-row Capture with inline preflight
    summary. Run history / detail pages deferred — no operator-
    blocking use case yet.
  - Destination naming convention (`.myvoip` postscript) is
    hardcoded in `domain.py` — make configurable before a
    migration with a different postscript. (The new default-mapping
    rule fixes this for tenant-level overrides; the `domain.py`
    fallback still trips for unmapped flows.)

### Phase 2-v prod-smoke checklist

The async preflight path (Celery worker + token-bucket rate-limiter,
shipped in commits 6f15284 + 601b411 + 9b609ae) is code-complete and
covered by 19+18+Cat-D tests, but no live customer preflight has
exercised it end-to-end on the sandbox EC2 host. Run these checks on
prod before the 50 Tel migration depends on it.

The first four are read-only (logs, container state); only #5 issues a
real preflight.

  1. **Worker container is running.** SSH to the prod host:
     ```bash
     sudo docker ps --filter name=celery-worker --format '{{.Names}} {{.Status}}'
     ```
     Expect: `nsmigrator-celery-worker Up <duration>`. If missing or
     restarting, check `sudo docker logs nsmigrator-celery-worker --tail
     50` for a config error (commonly: broker URL mismatch).

  2. **Worker is connected to the broker.** In the same logs:
     ```bash
     sudo docker logs nsmigrator-celery-worker --tail 100 | grep -E 'Connected to|ready\.'
     ```
     Expect: a `Connected to redis://redis:6379/1` line followed by a
     `celery@<hostname> ready.` line within seconds of container start.
     The docker-compose env override pins the broker to the docker
     service name (not localhost) — the in-`.env` value applies only to
     non-compose invocations.

  3. **Task is registered.** Same logs, near the `ready.` line:
     ```bash
     sudo docker logs nsmigrator-celery-worker --tail 200 | grep -A 5 '\[tasks\]'
     ```
     Expect: `preflight.start` listed under `[tasks]`. If missing, the
     `include=["app.tasks.preflight"]` in `celery_app.py` didn't take —
     usually a Python import error caught silently at worker startup.

  4. **Rate-limiter is wired (not just imported).** The limiter writes
     a Redis key per source-host on each acquire. Hit the redis CLI:
     ```bash
     sudo docker exec nsmigrator-redis redis-cli KEYS 'rl:*'
     ```
     Empty before any preflight runs; after step 5 below, expect at
     least one `rl:<hostname>` key with non-zero `tokens` field
     (`HGETALL rl:<hostname>`).

  5. **End-to-end preflight via the portal.** As an impersonating
     admin (Phase 1.7.2 flow) or a tenant user:
     - Pick a small source domain (single-domain credential is ideal —
       not the 602-domain reseller, which would actually exercise the
       rate-limiter for ~5+ minutes).
     - Click Capture. The UI should show "starting" → "polling
       (running)" → "completed" with the entity-count summary.
     - In Postgres, the `preflight_runs` row's `celery_task_id` should
       be non-NULL and `status='completed'`. Quick verify:
       ```sql
       SELECT id, status, celery_task_id, created_at, completed_at
       FROM preflight_runs ORDER BY created_at DESC LIMIT 1;
       ```
     - The worker logs should show
       `Task preflight.start[<task-id>] succeeded in <seconds>` near
       the timestamp.

  If any of 1-4 fail, the async path is silently degraded (or the
  worker is processing nothing) and the synchronous fallback isn't
  visible to operators. Surface the failing check before declaring
  Phase 2-v shipped for the roadmap.

### Next migrations

  1. **50 Tel** (Viirtue → Atlantech, ~3000 users, ~500 queues) —
     run preflight first and review counts; run the Phase 2-v
     prod-smoke checklist BEFORE the 50 Tel preflight (above), since
     synchronous-fallback at this scale would burn a 30-min API
     worker. Resolve the device + answer-rule PATCH gaps first;
     expect a 10-30 min run.
  2. **UponAI's own migration** — same tooling, after 50 Tel
     proves it at scale.

### Phase 1.7 — Admin impersonation (operator notes)

Lets an uponai_admin enter any active tenant's workspace via a
context-switch and operate fully within that tenant's scoped context.
Every audit row preserves the real admin actor (actor_user_id,
actor_role='uponai_admin') AND the impersonated tenant (tenant_id),
plus an explicit audit_metadata.impersonated_via_admin=true marker
auto-stamped at the audit.record seam.

**How to enter:** sign in as admin → click "Tenants" in the nav →
click "Enter" on the target tenant row. Banner appears (amber stripe
at the top of every page). You now see the tenant's credentials,
mappings, source domains, settings — same surfaces a tenant_user
sees, scoped to that tenant.

**First write per session:** a one-time non-dismissible dialog asks
you to confirm you're about to act on behalf of the tenant. Confirm
once; subsequent writes for the same session proceed silently. This
gate is SEPARATE from the per-migration typed-destination
confirmation Phase 4 requires — both layers remain.

**How to exit:** click "Exit impersonation" in the banner. Context
clears, admin nav restored.

**Four cooperative safety layers** (Phase 1.7.2 design — read full
proposal in this file under the impersonation section, or just trust
the behavior):

  1. Banner — non-dismissible, full-width amber stripe when active,
     red stripe when expired or torn down.
  2. Intent token (window.name) — Duplicate Tab / browser session-
     restore both fail the check, storage tears down, banner shows
     "stale context cleared".
  3. 2-hour TTL — entry timestamp; aged-out contexts force re-entry.
     Pure client-side gate; backend Celery jobs already enqueued
     continue independently (tenant_id is in their task args).
  4. First-write confirm — see "First write per session" above.

**Security invariants pinned by tests** (test_impersonation.py):

  - tenant_user sending X-Acting-Tenant → hard 403 (privilege-
    escalation attempt). The critical negative test.
  - audit_log row carries real admin actor + impersonated tenant_id
    + the JSONB marker. The load-bearing dual-actor assertion.
  - Target tenant must exist, not be soft-deleted, have
    status='active'. Suspended/archived/missing/deleted → reject.
  - Cross-tenant isolation: admin impersonating A cannot reach B's
    mappings (list or by id), credentials, or source-domain
    credential lookups. Any leak fails CI before reaching prod.
  - Switching impersonation flips the view per-request; no
    cross-request cache leak.

**Backend wire signal:** every authenticated request from the SPA
includes `X-Acting-Tenant: <uuid>` when impersonation is active.
get_current_user honors the header only when the caller is
uponai_admin AND the target tenant validates. Otherwise context falls
back to today's behavior (admin sees their own NULL scope, tenant_user
sees their own tenant).

### Live-dev DB recovery

The live-recon / migration work depends on runtime rows (tenant,
source+destination `platform_credentials`, the abc `domain_mapping`,
preflight captures) in the **`migrator`** database. Recreating the
Docker `postgres_data` volume wipes them.

  - **Tests do NOT cause this.** `tests/conftest.py` uses a separate
    `migrator_test` database with per-test transactional rollback;
    `tests/test_migrations.py` uses uniquely-named ephemeral DBs. A
    full `pytest` run leaves `migrator` untouched (verified). The
    wipe is always an external Docker event (`docker compose
    down -v`, a Docker volume reset, etc.).
  - **Recovery is one command:** `just bootstrap-live-dev` →
    `scripts/bootstrap_live_dev.py`. Idempotent; upserts the tenant,
    both credentials, and the abc mapping by fixed id. Platform
    secrets come from `/tmp/abc_creds.json` (or `$ABC_CREDS_JSON`) —
    never hardcoded, never committed. Then re-run the abc preflight
    for a fresh `preflight_run_id`.
  - Order after a wipe: `just db-migrate` → `just bootstrap-kms`
    (LocalStack KMS state is volatile too) → `just bootstrap-live-dev`
    → re-run preflight.

## Phase 2 framing

Phase 2 is **preflight** — capturing source-platform configuration into
structured + raw form so a later phase can replay it to the destination
platform. Read-only against NetSapiens; writes are Phase 3+.

### Core architectural decisions

1. **Capture pattern: structured + raw**. Every preflight entity table has
   two surfaces:
   - Typed columns for the fields we query / index now.
   - A `raw_response` JSONB column with the full unmodified API response.

   Add structured columns over time as needs surface. The raw column is the
   audit trail + recovery path: if we missed a field, it's still there.

2. **Field naming**: kebab-case in NetSapiens JSON, snake_case in Python
   and Postgres. Translation lives at the Pydantic layer via
   `Field(alias="kebab-name")`. Each Pydantic model also carries a `raw:
   dict[str, Any]` catch-all populated by a before-validator.

3. **One client class, methods per resource**. `NetSapiensClient` is
   constructed once per credential and reused across capture steps. Phase
   2-ii added `list_phone_numbers`, `list_time_frames`, `list_dial_rules`
   (+ singular getters) on the same class. Phase 2-iii/iv extend with
   `list_devices` / `list_users`. Don't build entity-specific clients.

4. **Errors normalized**. Typed exception hierarchy
   (`NetSapiensAuthError`, `NetSapiensNotFound`, `NetSapiensRateLimit`,
   `NetSapiensServerError`, `NetSapiensTimeout`,
   `NetSapiensInvalidResponse`). Each carries `status_code`,
   `netsapiens_code`, `netsapiens_message`. No raw httpx errors leak to
   callers.

5. **Read-only first**. Phase 2 has no POST/PUT/DELETE to NetSapiens.
   Destination-write logic is a separate class in Phase 3+. Don't
   prematurely couple read and write paths.

6. **Convergent state management** (future Phase 3+ design pattern, banked
   here so it isn't forgotten). When we start writing to the destination,
   the failure mode "user was created but didn't work" is the killer. The
   design goal: every destination state should be derivable from the
   source capture; any partial write should be detectable and reconcilable
   without operator intervention. Concrete shapes TBD in Phase 3 planning.

### Phase 2 dependency chain (capture order)

```
Domain  →  Address  →  Phone Number  →  Device  →  User
                                            ↑
                                       address-endpoint binding
                                       (path TBD as of Phase 2-i)
```

Each subsequent capture step references the prior. Phase 2-i covered
Domain + Address. Phase 2-ii covered TimeFrame(+TimeRange), PhoneNumber,
and DialRule. Phase 2-iii adds Devices (endpoint path TBD; will be
resolved by populating the test domain with a real device when the
captured device data becomes a 2-iii blocker). Phase 2-iv adds Users —
the entity that ties everything together.

## Banked findings worth carrying forward

### Manual SQL is intentional pre-Phase-2-vi

The `domain_mappings.source_credential_id` and `destination_credential_id`
columns landed in migration 010 (Phase 2-i) but no frontend UI exposes
them yet. Until Phase 2-vi (frontend integration), associating a credential
to a mapping requires manual SQL:

```sql
UPDATE domain_mappings SET source_credential_id = '<credential-uuid>'
WHERE id = '<mapping-uuid>';
```

Smoke testing Phase 2-i end-to-end requires this step. Not a bug; explicit
sequencing decision so Phase 2 backend ships before Phase 2 frontend
work.

### Probe + Client coexist (technical debt to revisit)

`app/services/netsapiens_probe.py` (Phase 1.4) and `app/engine/netsapiens/`
(Phase 2-i) both implement OAuth2 password-grant token exchange. Probe is
"does this credential work?" used by credential create/reprobe. Client is
"fetch data" used by preflight orchestration. Different responsibilities,
acceptable controlled duplication. Revisit dedup when a third NetSapiens
auth path emerges (likely Phase 3 destination-write layer).

### lucide-react@1.x class-name fragility (frontend discipline)

`HelpCircle` icon emits `lucide-circle-question-mark`, not the
`lucide-circle-help` naming the icon's import name would suggest. Discipline
banked from Phase 1.6b-i: new frontend tests query icons by `data-testid`
or `aria-label`, never by lucide-emitted class names.

### Body-shape validation discipline

Phase 1.5 probe bug: a parked-domain holding page returned 200 with
`Content-Type: text/html` and the probe accepted it as success. Now the
probe + the NetSapiens Client both reject 2xx responses whose content-type
isn't `application/json` as `NetSapiensInvalidResponse`. Pattern repeats:
status code alone is not validation; the body shape matters.

### The "one-line elsewhere too" discipline

Phase 1.6b-iii fix-up: the body-background gradient was invisible because
5 separate `<main className="bg-background ...">` wrappers were covering it.
Each was a 1-line edit. Doing the sweep in a single commit avoided
accumulating drift across multiple sub-commits. Discipline: when a fix is
one line and the bug class is "this would happen elsewhere too," fix the
elsewhere too in the same commit.

### Probe-label vs probe-content

Banked from Phase 2-iii audit (D4). Probe filenames and labels are
operator-supplied annotations and are not authoritative. The 2-iii
audit found `122_aa_attendant_detail.json` was byte-identical to
`89_user_aa2000.json` despite the label implying it contained
attendant-tree data — both probes hit `/users/2000` and returned the
plain user record.

**Concrete rule:** always verify the actual URL, status code, and
response body before using a probe as evidence. Do not infer endpoint
semantics from filename alone. When citing a probe in a plan or design
doc, quote the URL line, not the filename.

### N+1 per-user detail dominates large-domain cost

Banked from Phase 2-iii (Q3). The 2-iii capture chain issues N extra
HTTP calls (one per user) to pick up `recording-configuration` from
the `/users/{ext}` detail endpoint. For abc (10 users), that's 23
total calls in the 2-iii block; for a domain with 500 users, the
per-user detail dominates at ~500 calls.

**Acceptable for 2-iii sync orchestration** (manual operator trigger,
small test domains). **Phase 2-v Celery + token-bucket rate-limiter
handles real customer scale** (100+ users, multiple concurrent
migrations). Bank the cost expectation so 2-v plan-mode doesn't
re-derive it.

**The detail call is non-negotiable** (D1): `recording-configuration`
is compliance-load-bearing for Phase 3, and the list endpoint omits
it. Cannot be avoided without losing compliance fidelity.

### Soft-FK alignment between captured business entities

Banked from Phase 2-iii (Q4). Cross-entity references between
captured business entities (e.g., `preflight_call_queue_agent.login_username`
referencing `preflight_user.login_username`) are deliberately NOT
enforced as Postgres FK constraints. Reasoning:

- **Capture-verbatim discipline first**: we capture each entity from
  its source endpoint without depending on prior captures. FK
  constraints would require parent-must-exist-first ordering even
  when an alignment mismatch is the interesting signal.
- **Alignment warnings are the right surface**: the 8 warning codes
  in §3.5 of the 2-iii plan surface every cross-entity drift as
  structured run-time data, queryable per-run.

**What still gets a FK**:
- Infrastructure refs (tenant_id, preflight_run_id,
  preflight_domain_id): CASCADE for clean run-delete.
- Parent-child within an entity hierarchy
  (`preflight_user_answer_rule.preflight_user_id` →
  `preflight_user.id`): CASCADE per the
  `preflight_time_frame_days_of_week` precedent from 2-ii.5.

**What stays soft**:
- `preflight_call_queue.source_callqueue_ext` ↔
  `preflight_user.source_user_ext` (queue should have backing
  system-queue user, alignment-warned if not)
- `preflight_call_queue_agent.login_username` ↔
  `preflight_user.login_username` (alignment-warned)
- `preflight_user.emergency_address_id` ↔
  `preflight_address.source_emergency_address_id` (alignment-warned)
- `preflight_auto_attendant.source_user_ext` ↔
  `preflight_user.source_user_ext` (alignment-warned)

### classify_user normalization pattern

Banked from Phase 2-iii (D3). The `service-code` discriminator on
NetSapiens user records can arrive as: empty string `""`, `None`
(key missing or JSON null), or whitespace-wrapped values (legacy
records). All three collapse to the `"standard"` variant.

Canonical normalization (Phase 2-iii ships):
```python
service_code = (raw.get("service-code") or "").strip()
```

Pattern reapplies to any future entity with a `*-code` or `*-type`
discriminator that has a default/empty/null variant. Don't use
Pydantic Discriminator in those cases — Pydantic v2 Discriminator
dispatch is too strict for the empty-string + whitespace + missing
normalization we need. Explicit `classify_xxx(raw: dict) -> str`
function dispatches before Pydantic validation; warning fires on
the `"unknown"` escape hatch.

### CHECK-constraint over Postgres ENUM for variant tags

Banked from Phase 2-iii (Section 4 review). The `classify_variant`
column on `preflight_user` uses a Postgres CHECK constraint, not a
native Postgres ENUM type.

- **Migration symmetry**: adding a new enum value requires
  `ALTER TYPE ... ADD VALUE`, which can't run inside a transaction
  on Postgres < 12 and requires special handling on 12+. CHECK
  constraint extensions are plain `DROP CONSTRAINT` + recreate,
  symmetric across all versions.
- **Schema-validation preserved**: CHECK gives the same insert-time
  validation as ENUM.
- **Precedent**: `preflight_address.scope` already uses CHECK with
  the same pattern (`scope IN ('domain', 'user')`).

**Discipline for future sub-phases**: if 2-iii.5 (or any later
sub-phase) discovers a 6th `service-code` variant in production
data, the migration must `DROP CONSTRAINT
preflight_user_classify_variant_check` and recreate it with the new
value included. The variant-tag value set is part of the schema;
extend it explicitly per discovery rather than letting
`unknown`-bucketed records pile up indefinitely.

### Multi-endpoint merge into one row

Banked from Phase 2-iii (§5.6.6). The `_call_queue_to_row` converter
merges two API responses (list endpoint + detail endpoint) into a
single `preflight_call_queue` row. Merge semantics:

- **str-typed fields**: `detail_record.field or list_record.field`
  (Python falsy-or-fallback). Empty string in detail falls through
  to list. Detail overlays list when detail has a non-empty value.
- **int-typed fields**: `detail_record.field if detail_record.field
  is not None else list_record.field`. Preserves `0` as a valid
  value (the falsy-or pattern would lose it).
- **detail-only fields** (recording_configuration): sourced from
  detail only.
- **list-only fields** (agent_loggedin_count, etc.): sourced from
  list only.
- **raw_response**: carries both endpoints' raw bags as
  `{"list_endpoint": ..., "detail_endpoint": ...}` for full audit.

**Known untested in production**: the merge has no test against
actually-divergent data. Real probes show no field-value divergence
between list and detail endpoints — only field-set divergence.

**Verification surrogate caveat (2-iii live verify, 2026-05-16)**:
the abc verification reused probe 130 (Park 1's detail) as the
detail-endpoint mock for all three parks. The merge code did the
expected thing — `detail_record.description = "Park 1"` overrode
the list-endpoint values `"Park 2"` / `"Park 3"`. This artificially
exercised the merge code path but does not represent a real
production divergence. First real divergence between detail and
list endpoints on a populated customer domain still pending —
expect it to surface as a live-verification finding.

**Generalizes to**: any future entity that needs list+detail merge.
Reuse the falsy-or pattern for strings, `is not None` for numerics.
Keep both raw bags in the audit blob.

### Entity-type discriminators

Banked from Phase 2-ii.5. NetSapiens entities that carry a `*-type`
field can be multi-shape: different schemas under the same entity
name, distinguished by the type-field value. TimeFrame is the first
case — `timeframe-type` discriminates `always` (sparse list-record,
no nested data) vs `days-of-week` (nested
`timeframe-days-of-week-array` with per-day window pairs). Both
shapes share the same list endpoint URL.

**Concrete rule:** before declaring any new NetSapiens entity model
in `models.py`, grep the probe data for a `{entity}-type` field. If
present, model as `Annotated[Union, Discriminator(...)]` with one
variant per observed value. Reserve the migration's child-table
layout to match the shapes — don't cram different shapes into one
table (the `preflight_time_range` table from 2-ii was the mistake
2-ii.5 corrected: every column NULL because the obsolete model never
matched real data).

**Pydantic-validation note:** discriminated-union type aliases
(`TimeFrame = Annotated[A | B, Discriminator("field")]`) are *types*,
not classes — there is no `TimeFrame.model_validate(...)`. Use
`pydantic.TypeAdapter(TimeFrame).validate_python(record)` instead.
A `TypeAdapter` instance is cheap to construct once at module scope.

**Failure mode pinned by tests:** missing discriminator field and
unknown discriminator value (e.g., the obsolete `"recurring"`) both
raise `ValidationError`. Without these tests, silent dispatch to the
wrong variant could re-introduce the kind of shape drift this whole
sub-phase was correcting.

Parallel to URL-contract / list-detail-divergence / polymorphic-fields:
those three pin *which URL*, *which shape per URL*, *which type per
field*; this fourth pins *which schema per type-discriminator*. All
four apply to every new entity.

### Verification methodology: row count + sample-row column inspection

Banked from Phase 2-ii.5. Phase 2-ii live-verified "clean" against
claude.com.mv on 1090b86 and reported 7 `preflight_time_range` rows
captured. The verification looked at *row count only*; the rows
were silently all-NULL because the `TimeRange` Pydantic aliases
didn't match the real API field names. The bug only surfaced when
2-iii reconnaissance opened the rows.

**Concrete rule:** live verification of any new capture path must
include:
1. Row count per child table (rowcount === expected from probe).
2. Sample-row column inspection: pick one row, dump its structured
   columns, confirm they carry the expected values from the probe.
   At minimum check 2-3 load-bearing columns per entity.
3. `raw_response` JSONB spot-check: the audit trail must be intact
   even when the structured columns are correct (catches the inverse
   bug — model parsed cleanly but raw was lost).

Row count alone is the cheap-to-fool signal; structured-column
inspection is the expensive-but-load-bearing one. Always do both.

### N+1 detail-fetch reversal (Phase 2-ii.5)

Phase 2-ii's TimeFrame fix-up introduced an N+1 detail-fetch loop:
the orchestrator called `get_time_frame(domain, name)` for each
record returned by `list_time_frames(...)` to pull the nested
`time-range-data` array. 2-ii.5 dropped this loop entirely.

Why the reversal:
- Real probe data shows the list endpoint already embeds the full
  nested array for `days-of-week` records. No detail-endpoint
  enrichment was actually needed.
- The detail endpoint (when consulted) returns a shape that *omits*
  the `timeframe-type` discriminator — incompatible with the
  Pydantic discriminated-union dispatch we needed anyway.
- The N+1 was load-bearing only for the obsolete recurring shape
  that never existed in real customer data.

**Discipline:** before adding an N+1 fetch loop, confirm the list
endpoint actually omits the data you need against real probe data.
N+1 is a real cost (latency, rate-limit exposure) and is often
unnecessary; the list endpoint is usually self-sufficient.

### Inconsistent casing on a single field

Banked from Phase 2-ii.5. NetSapiens's `TimeFrameDaysOfWeek` parent
record uses `end_on` (underscored) for one field while every sibling
field uses `kebab-case`. We alias the underscored form verbatim and
comment the anomaly inline rather than try to normalize.

**Discipline:** don't predict where API hygiene drift will appear —
just alias each field exactly as it arrives in the probe data, and
add an inline comment when a single field breaks the prevailing
casing convention. If a future entity surfaces several
inconsistent-casing fields, that's a signal of broader API drift
worth flagging in PROJECT_ROADMAP, not silently smoothing over.

### Polymorphic user-input fields

Banked from Phase 2-ii live verification bug #4. NetSapiens API fields
that hold *user-input identifiers* (extension numbers, CID values,
dial-rule translation targets, dest-user routing) return whatever JSON
type the original input had — a numeric extension comes back as JSON
`int`, a named queue/AA target as `str`, substitution tokens like
`"<OwnDomain>"` / `"[*]"` / `"<CallerCidEmgr>"` as `str`. Fields that
look *structural* (host, scheme, application token, enum value) come
back as `str`.

Generalizes the `day_of_week_number: str | int` lesson from the
TimeRange model — that was the first instance; bug #4 surfaced that the
pattern is broader than one field.

**Concrete rule:** any Pydantic field for a NetSapiens entity whose
value can come from end-user input must declare `str | int | None`
(not `str | None`). Coerce to `str` at the DB-write boundary via the
shared `_stringify` module-level helper in
`app/services/preflight.py`. DB columns stay TEXT.

**How to apply** when adding a new field:
- If the UI lets the user type a number into it → polymorphic.
- If the value comes from an enum, vocabulary, or host name → `str`.
- If unsure → widen defensively. The cost is zero; the cost of being
  wrong is another live-verification round trip.

**Test discipline:** every polymorphic field gets a *paired* model-shape
test — one with `int` input, one with `str` input. Asymmetric coverage
is how the original bug class escaped 2-ii's unit-test pass; pairing
makes the polymorphism explicit so a future refactor that quietly
narrows the union back to `str | None` fails loudly.

**Parallel to URL-contract and list/detail disciplines:** URL-contract
pins *the URL the client constructs*. List/detail pins *every shape
the model accepts from each endpoint*. Polymorphic-fields pins *every
type each field can carry*. An entity needs all three checks.

### List-endpoint and detail-endpoint shapes diverge

Banked from Phase 2-ii live verification. NetSapiens often returns a
*summary* shape on its list endpoints and a *detail* shape on its
per-resource GETs — different field names for what's logically the
same value.

Concrete example (2-ii ship-blocker):
- `GET /domains/{d}/timeframes` returns records keyed `timeframe-name`,
  `timeframe-id`, `timeframe-type`, `user`. No nested `time-range-data`.
- `GET /domains/{d}/timeframes/{name}` returns the same logical entity
  keyed `time-frame` with the nested `time-range-data` array attached.

**Why this slipped past unit tests in the original 2-ii ship:** the
fixture was built from the *detail* shape (documented in the SDK), and
the list-endpoint test happily mocked the list URL with a detail-shaped
body. Pydantic parsed cleanly; live API used the *other* shape; the
model raised `ValidationError`. Tests were testing themselves, not the
API surface.

**How to apply (parallel to the URL-contract discipline from 2-i):**

- The URL-contract discipline pins *the URL the client constructs.*
  This list/detail discipline pins *every shape the model accepts.*
  They are independent; an entity needs both.
- When adding a new entity that has both a list endpoint AND a detail
  endpoint, write **two** model-shape tests: one for each shape, built
  from real probe data of the corresponding endpoint, not from the
  SDK docs and not synthesized from the other shape.
- Use `Field(validation_alias=AliasChoices("list-shape-name", "detail-shape-name"))`
  on the load-bearing identifier so a single Pydantic model accepts both.
- When the list endpoint omits structured data the migration needs
  (e.g., nested time ranges), the service layer must call the detail
  endpoint per list-record (N+1). Document the N+1 at the call site —
  it's intentional, not a perf bug.
- Don't trust SDK docs alone for shape. The list-endpoint shape may not
  be documented at all; probe data is the only authoritative source.

### Alignment warnings: smoke signal vs. phase status

Banked from Phase 2-ii audit. The original 2-ii plan proposed three
alignment-warning cases; only one survived the audit (dial rule
references uncaptured DID). The other two — "dial rule references a
time-frame we didn't capture" and "phonenumber points at a user/queue
we haven't captured yet" — would fire noisily on every realistic
pre-completion mapping because Phase 2-ii lands before users/queues
(2-iv) and the timeframe→dialrule relationship doesn't enforce a FK in
the data anyway.

**Discipline:** alignment warnings must distinguish *real anomalies*
from *expected pre-completion state*. If a warning would fire on every
realistic mapping at the current phase, it's not a smoke signal — it's a
phase-status note that belongs in PROJECT_ROADMAP, not the run-time log.
A warning channel that's always noisy is a warning channel nobody
reads.

### Strict-by-default helpers over "best effort"

Banked from Phase 2-ii's `_extract_did_from_match_to_uri`. The helper
parses dial-rule match-to-uri values for a leading E.164 DID (10-15
digits + underscore prefix). A loose parser (e.g., "any string of 10+
digits") would extract spurious DIDs out of every platform-default rule
— `Emerg*`, `sip:911@*`, `*` — and fire false-positive warnings.

**Discipline:** when a parser feeds a downstream warning channel,
prefer false-negatives to false-positives. The cost of missing a
legitimate match using an exotic shape we didn't anticipate is much
lower than the cost of burying real anomalies under noise. Pin the
strict contract in tests with explicit rejection cases for the known
platform defaults.

### Dial rules live at a doubled path

The dial-rules endpoint is `/domains/{d}/dialplans/{d}/dialrules`. The
domain segment appears twice — once for the domain, once for the
dial-plan name. In v2 the dial-plan name is conventionally the domain
name itself for in-domain dial plans, which we treat as "the only kind
of dial plan we capture for now" in 2-ii. Cross-domain or shared dial
plans are out of scope; revisit if a real customer's source platform
needs them. The URL contract is pinned in
`test_list_dial_rules_url_path_doubles_the_domain`.

### day-of-week-number is polymorphic (str OR int)

The `time-range-data.day-of-week-number` field arrives from the live API
as either:
  - An integer 1-7 (typical: Mon-Fri rows in a "Business Hours" frame)
  - The wildcard string `"*"` (typical: every-day frames like "Lunch"
    or holiday date-range blocks)

Pydantic accepts both via `str | int`. The DB column is text; the
service-layer converter coerces ints to str at write time so either form
persists identically. `invert-match` shows similar churn (`""`, `"yes"`,
`"no"`); kept as `str | None`.

## Phase 2-iv guardrails (banked from 2-i live verification)

### `show_all_personal=yes` is a trap door

The flag causes `/domains/{domain}/addresses` to return a mixed set of
entity types in a single response:

1. Actual address records (E911 / location)
2. Address-endpoint bindings (user-to-address mappings)

Both happen to validate against the `Address` Pydantic model with
`extra="allow"`, producing corrupt rows in `preflight_address` —
`source_user_id="address_endpoint"` literal string,
`source_emergency_address_id` holding a phone number, etc.

**MUST NOT re-enable** until Phase 2-iv ships a separate
`preflight_address_endpoint` table AND a pre-validation entity-type
router that picks the right Pydantic model BEFORE
`Address.model_validate` runs (not after — `extra="allow"` swallows
the wrong-shape data silently).

See `NETSAPIENS_API_SPEC.md` gotcha #9 (line 1612) + §6.6. The
discipline note: **entity-type routing must happen pre-Pydantic, not
post.** The capture-verbatim principle (`raw: dict[str, Any]` +
`extra="allow"`) means the parser can't be relied on as a type
boundary — the router has to.

### Phase 2-i intentionally captures domain-level addresses only

Bare `/domains/{domain}/addresses` (no `show_all_personal`) returns
address records, not bindings. That's the 2-i contract:
`preflight_address` holds the captured rows; per-user overrides
defer to 2-iv.

If a 2-i smoke test surfaces `preflight_address` with `source_user_id`
populated (not NULL), or with `source_emergency_address_id` that
doesn't look like an address ID (e.g., a phone number), the
`show_all_personal=yes` flag has been re-enabled prematurely — revert
before the binding table lands.

## Open questions worth banking

### Address-endpoint binding path

The `/domains/{domain}/address-endpoints` path (or whatever it's actually
called) is needed to bind individual user/device records to a captured
address. Probed in Phase 2-i recon and returned 404. Likely a different
URL path or a different binding mechanism — resolved during Phase 2-iii
or 2-iv when real devices/users land on the test domain.

### Device endpoint path

`/domains/{domain}/devices` returned 404 in probe. Phase 2-iii blocked on
finding the real path. Plan: populate the test domain (claude.com.mv on
Viirtue) with at least one device, then re-probe — the response body's
URL structure usually reveals the right path.

### PIDF-LO regeneration vs passthrough

Address records carry a `address-formatted-pidflo` field — multi-line XML
envelope, ~600 chars. Phase 2 captures verbatim. Phase 3 needs to decide
whether to write the captured XML to the destination or regenerate from
the structured address fields. Not a Phase 2 concern; flagged here so
it isn't forgotten.

### Real-device-first mobile Safari watchpoint

`background-attachment: fixed` on body (Phase 1.6b-iii fix-up) can cause
repaint cost on mobile Safari. Currently shipped; profile if real-device
testing surfaces scroll jank. If we ever ship a real-device-first product
variant, this is the first place to check.

### Dial-translation / NMS-level config (resolved during 2-ii)

The earlier 2-ii planning note worried that dial translations might
live at an NMS-only surface outside the standard v2 API. Recon during
2-ii confirmed the standard path
`/domains/{d}/dialplans/{d}/dialrules` does expose the in-domain dial
rules including translation fields (`dial-rule-translation-*`,
`dial-rule-application`, `dial-rule-parameter`). Shared / cross-domain
dial plans remain an open question — revisit if a real customer's
source needs them.

May 16, 2026
PHASE 2 ARCHITECTURE — Unified User Capture (discovered Phase 2-iii reconnaissance)

NetSapiens uses a single /domains/{d}/users endpoint as the master entity
table for all user-shaped objects:

- Real users (humans with login credentials and devices)
- system-tod: auto-created when a DID is configured with time-frame
  routing. Hosts the routing logic for that DID. Name pattern:
  "TOD {phonenumber}".
- system-queue: backing user for a Call Queue or Call Park. Created
  when the user adds a queue/park via the UI.
- system-attendant: backing user for an Auto Attendant (presumed —
  needs probe confirmation).
- Possibly other system-* variants.

DISCRIMINATOR FIELD: service-code

  "" or null → real user (presumed; needs probe confirmation)
  "system-tod" → time-of-day routing user
  "system-queue" → call queue / call park backing user
  "system-attendant" → auto attendant backing user (presumed)

Note: user-scope is NOT the discriminator. Both TOD and Park records
show "user-scope": "Basic User". The UI's "Hide System Users" filter
keys off service-code being non-empty (presumed).

PHASE 2 SUB-PHASE TREE (revised from 9 to 7):

2-i:   Domain + Address ✅
2-ii:  Phone Number + Time Frame + Time Range + Dial Rule ✅
2-iii: Device
2-iv:  User (unified — all service-codes including real users, system-tod,
              system-queue, system-attendant). Plus per-user sub-captures:
              - Answer rules (real users)
              - Menu trees (attendants)
              - Agent lists (queues)
2-v:   Async job runner
2-vi:  Frontend
2-vii: NMS Dial Translation special filtering (if needed beyond /dialrules)

Phase 2-iv is now a larger sub-phase than previously scoped, but the
overall Phase 2 count drops by 3 sub-phases (former 2-iv Auto Attendant
and former 2-v Call Queue both collapse into 2-iv User capture).

CUSTOMER MIGRATION IMPLICATIONS:

Simple customers (per Phase 2-iv shippability check) become migratable
after 2-iv ships, not 2-vi as previously planned. That's a meaningful
timeline acceleration. The 2-4 customers identified as "simple" can
migrate once 2-iv lands.

PHASE 3 (WRITE) IMPLICATIONS:

Phase 3 user-write logic must handle service-code dispatch:
- service-code="" → POST /users normally
- service-code="system-tod" → DO NOT POST; auto-created by destination
  when the parent DID is created
- service-code="system-queue" → may need POST /callqueues (different
  endpoint, returns user-record-shaped result)
- service-code="system-attendant" → may need POST /attendants
  (different endpoint)

The capture is unified (one POST /users-shaped record per entity in
2-iv) but the write may need to dispatch to different POST endpoints
based on service-code. Bank as Phase 3 design question.

## PHASE 2-ii.5 BUG: TimeFrame schema doesn't handle legacy `days-of-week` type

Discovered Saturday May 16 during Phase 2-iii reconnaissance probing
abcrefrigeration.com (legacy non-postfix domain).

### The bug

NetSapiens has two distinct TimeFrame entity shapes returned from
the same /domains/{d}/timeframes endpoint, distinguished by
`timeframe-type`:

**Type A: "recurring"** (newer; claude.com.mv "Business Hours")
- Top-level fields: time-frame, domain, user, time-range-data
- Nested: time-range-data[] with ordinal-order, day-of-week-number,
  start-time, end-time, invert-match, start-date, end-date
- Phase 2-ii shipped Pydantic model targets this shape

**Type B: "days-of-week"** (older; abcrefrigeration.com "Night")
- Top-level fields: timeframe-name, domain, user, end_on (underscored,
  not kebab), timeframe-id, timeframe-type, timeframe-days-of-week-array
- Nested: timeframe-days-of-week-array[] with 14 day-of-week-time-pair
  fields per entry (sunday-begin-time-1, sunday-end-time-1, ...,
  saturday-end-time-2) plus 8 recurrence-* fields plus expiry-datetime
- Phase 2-ii shipped Pydantic model DOES NOT MATCH this shape

### Impact

Phase 2-ii's shipped TimeFrame Pydantic model will fail validation
when capturing time frames from any domain with type=days-of-week
time frames. Most legacy (non-postfix) domains likely use this
older shape because the recurring type was added more recently.

### Fix approach (TBD — for Phase 2-ii.5)

Pydantic discriminated union on `timeframe-type`:
- type=recurring → existing TimeFrame model
- type=days-of-week → new TimeFrameDaysOfWeek model with the
  14-field-per-entry shape

DB schema:
- Either add 14 day-time-pair columns + recurrence columns to
  preflight_time_range (large schema expansion)
- Or add a separate preflight_time_frame_days_of_week table for
  this entity type only

Service layer:
- Branch on timeframe-type to populate the right child table

Live verification:
- Must test against BOTH claude.com.mv (recurring) AND
  abcrefrigeration.com (days-of-week)


### Discovered also today (related but separate)

1. `/dialplans` list endpoint returns 404 (no v2 way to enumerate
   dial plans per domain). Multiple dial plans may exist per domain
   (e.g., abcrefrigeration.com has both abcrefrigeration.com and
   abcrefrigeration.com.mv dial plans). Bank as Phase 3 design
   question: how does the migration tool discover all dial plans
   for a domain?

2. service-code is the discriminator for user-shaped entities:
   - service-code="" → real user
   - service-code="system-queue" → call queue / call park backing user
   - service-code="system-tod" → time-of-day routing system user
   - service-code="system-attendant" → (presumed) auto attendant
     backing user
   This confirms the unified /users entity table architecture for
   Phase 2 (formerly 2-iv + 2-v collapsed into one capture).

3. user-scope is permissions tier ("Office Manager", "Basic User"),
   NOT entity type discriminator. Yesterday's earlier hypothesis
   was wrong.

4. Phase 2-i and 2-ii code paths work correctly on legacy non-postfix
   domains for everything EXCEPT time frames (per the bug above).
   Dial rules, phone numbers, domain, address all probed clean.

5. abcrefrigeration.com has a SECOND empty dial plan named
   abcrefrigeration.com.mv. Origin unknown — possibly auto-created
   when Viirtue rolled out the .mv postfix feature. No active
   routing rules; safe to ignore for Phase 2.

   **Note:** `user-scope` is NOT the discriminator (Shawna shows "Office
Manager", Park 1 shows "Basic User" — that's permissions tier).
service-code is the entity-type discriminator.

### CONFIRMED: Phase 2-i and 2-ii code paths work on legacy non-postfix domains

abcrefrigeration.com (no `.mv` postfix) probed clean on:
- Domain detail ✓
- Phone numbers ✓
- Dial rules (path: /domains/{d}/dialplans/{d}/dialrules — dial-plan
  name equals domain name even for legacy domains) ✓
- Users endpoint ✓

EXCEPT timeframes (per the critical bug above).

### Phase 3 design questions surfaced (not Phase 2 fixes)

1. **Multiple dial plans per domain.** abcrefrigeration.com has TWO
   dial plans: `abcrefrigeration.com` (20 active rules) AND
   `abcrefrigeration.com.mv` (0 rules, empty). The `/dialplans` list
   endpoint returns 404, so there's no v2 way to enumerate dial plans.
   How does Phase 3 discover all dial plans for a domain?

2. **TOD users on destination platform.** When Phase 3 migrates a DID
   to a destination platform, the destination presumably auto-creates
   its own TOD system user. The captured source TOD user should NOT
   be POSTed to the destination. Phase 3 user-write logic must dispatch
   on service-code:
   - service-code="" → POST /users normally
   - service-code="system-tod" → SKIP (auto-created by parent DID)
   - service-code="system-queue" → POST /callqueues (different endpoint)
   - service-code="system-attendant" → POST /attendants (different endpoint)

3. **system-park vs system-queue.** Parks and Queues both show
   service-code="system-queue" on captured data — but the UI lets you
   distinguish "Call Park" type (single occupancy) from real queues.
   The distinction is likely in `dial-plan` field or a different
   non-yet-inspected field. Bank as Phase 2-iv field-inspection task.

### Phase 3 timeline implication

Customer migration phasing strategy (Option C from May 15):
- Phase 2-iv ships → 2-4 simple customers become migratable
- Previously thought Phase 2-vi was the gate — that gate moved earlier
  because AA + Queue capture collapse into 2-iv via service-code

Estimated cumulative timeline (revised):
- Phase 2-ii.5 fix: 3-4 hours focused
- Phase 2-iii (devices): ~3-4 hours focused
- Phase 2-iv (unified users + per-user config): 6-12 hours focused
  (larger sub-phase than originally scoped)
- Phase 2-v (async runner): 4-6 hours focused
- Phase 2-vi (frontend integration): 6-10 hours focused

At 18 hours/week, Phase 2 complete in ~3-4 weeks. Then Phase 3 starts.

### service-code catalog (REAL DATA from abcrefrigeration.com)

Confirmed values across 10 users on a real production domain:

| service-code | Count | Entity type | Example |
|---|---|---|---|
| `""` (empty) | 5 | Real user | Shawna, Todd, Ext 4000 |
| `"system-aa"` | 1 | Auto Attendant | Auto Attendant 2000 |
| `"system-queue"` | 4 | Call Queue OR Call Park (NEEDS SECONDARY DISCRIMINATOR) | Day Call Queue 2001, Park 1/2/3 |
| `"system-tod"` | n/a | Time-of-day routing user (confirmed on claude.com.mv) | TOD 12124716024 |

CORRECTION FROM YESTERDAY: Auto Attendant service-code is `"system-aa"`,
NOT `"system-attendant"` as previously predicted. The probe caught it
before we shipped code with the wrong string match. Real-data probing
saves at least one Phase 2-iv fix-up cycle.

FOLLOWUP NEEDED IN PHASE 2-iv:
Parks and Queues share `service-code: "system-queue"`. Secondary
discriminator needed to distinguish them. Likely lives in queue-specific
config endpoint (probably /domains/{d}/callqueues/{ext} or similar).
Probe that during Phase 2-iv reconnaissance.

USER-SCOPE OBSERVATION:
- "Office Manager" — assigned to real users with admin permissions (Shawna, Ext 4000)
- "Basic User" — default for everything else (real users + all system users)

user-scope is permissions tier, not entity discriminator. Confirmed twice now.

## VERIFIED 2026-05-16: Phase 2-ii TimeRange capture latent bug

Schema and Pydantic model agree (time_begins/time_ends/date_begins/date_ends),
but neither matches real API (start-time/end-time/start-date/end-date). Real
data flows into raw_response JSONB; all 6 structured columns are NULL on real
captures. capture-verbatim discipline saved us; Phase 3 will re-parse from
raw_response if structured columns aren't fixed first.

Confirmed via:
- grep TimeRange Pydantic model in models.py (deployed code)
- \d preflight_time_range (deployed schema)
- probe 29 (real API response for /timeframes/Business%20Hours)

Phase 2-ii.5 fixes via Option α (drop preflight_time_range, add
preflight_time_frame_days_of_week + 'always' variant). Plan saved to
notes/phase-2-ii-5-plan.md, awaits Monday approval.

Lesson banked: "live verification clean" must include sample-data
inspection of structured columns, not just row counts. Yesterday's
verification reported 7 rows but didn't check column values — that's
exactly how this bug slipped through. Bank as Phase 2 discipline
extension to "DB row count > mock return value": "DB row count +
sample-row column inspection."

## Phase 2-iv banked disciplines (11-19)

Nine disciplines banked during Phase 2-iv device-capture implementation
(plan-mode Sections 1-6, then 13 implementation steps with verification
gates between each). Cumulative across all phases: 19 disciplines.

### Discipline 11: /phones list payload is canonical (no detail endpoint exists)

No detail endpoint is used in Phase 2-iv. The /phones list payload
carries all 72 fields per record. Do not add N+1 phone detail fetching
unless a verified endpoint is later discovered.

### Discipline 12: Selective raw-response redaction for credentials only (NOT blanket PII)

Capture-verbatim discipline yields to security for credential-bearing
fields. Passwords and authentication secrets are redacted to sentinel
`[ENCRYPTED]` in raw_response JSONB and stored encrypted in dedicated
structured columns. Plaintext exists only as ciphertext + KMS-wrapped
DEK. Decryption requires explicit KMS call + audit-log entry. Apply
this pattern to authentication secrets/passwords/tokens/private keys.
For general PII (names, emails, caller IDs, emergency address data),
decide field-by-field — do not blanket-redact. Audit fidelity for PII
supports legitimate operational needs.

### Discipline 13: Encrypt every plaintext copy of a credential field

When the same credential appears on multiple captured entities (due to
overlap between source API endpoints), encrypt every copy uniformly.
Soft-FK alignment means a secondary copy of a credential may exist in
a different row from the primary. Defense-in-depth requires no
plaintext credential fields at rest. The per-row encrypted_dek
envelope supports multiple encrypted fields per row efficiently —
additional encrypted fields cost 3 cols (encrypted/iv/auth_tag) + 1
boolean (_present), not per-field KMS overhead.

### Discipline 14: SIP URI as cross-cutting endpoint identity

`device-sip-registration-uri` on preflight_user_device matches
`callqueue-agent-id` on preflight_call_queue_agent exactly. Phase 3
write engine uses SIP URI as the join key for agent ↔ device binding.
Phase 2 captures both ends independently; the join is informational,
not enforced via FK (per soft-FK alignment discipline).

### Discipline 15: API field-name decoration quirks (; and == in keys)

NetSapiens v2 returns some field keys with embedded semicolons + ==
patterns (e.g.
`device-provisioning-sip-uri-1-shared-line-enabled;private==no;shared==yes`).
The decoration carries data inside the KEY, not the value. Pydantic
`Field(alias=...)` handles these literally; SQLAlchemy column names
must be sanitized identifiers. Bank as raw_response-only via
`extra="allow"` unless Phase 3 needs structured access.

### Discipline 16: Cumulative HTTP cost banked for Phase 2-v

Per-domain preflight HTTP cost after Phase 2-iv:

    2·u_standard + U + Q + 5

where U = total users, u_standard = standard variant users, Q = call
queues. For a 500-user, 50-callqueue customer with 450 standard users:
~1,455 HTTP calls per preflight run. Phase 2-v Celery + token-bucket
rate-limiter handles real customer scale.

### Discipline 17: Decorated field keys raw_response only (S1 path a)

NetSapiens API field keys with embedded `;` or `==` decorations are
captured into raw_response via `extra="allow"` and not structured into
columns unless Phase 3 needs the structured access. If structured
columns are later required, use a sanitized column-name strategy
(drop the decoration from the column name; preserve in raw_response).
Path (b) — structured columns with sanitized names — is filed as
2-iv.x deferred work.

### Discipline 18: Cross-encrypted-field row invariant

When any encrypted-field `_present=true` on a row, `encrypted_dek`
MUST be non-NULL. Enforcement is service-layer, not CHECK constraint
(multi-column boolean CHECK gets brittle as fields are added).
`encrypt_row_fields` / `decrypt_row_fields` helpers preserve this
invariant by construction: non-empty plaintext dict generates a DEK;
empty dict returns `b""` (no DEK). Unit tests verify the invariant
for both `preflight_phone` (1 encrypted field) and
`preflight_user_device` (2 encrypted fields sharing one DEK).

### Discipline 19: Alembic migrations are historical snapshots

Migration files define their own frozen constants inline at creation
time. Do not import live application constants (CHECK expressions,
enum values, table names) from app code into Alembic migration files.
Reasoning: migrations are versioned history; a
downgrade-then-upgrade of an old migration must produce the same DDL
it originally produced. Importing live constants couples migration
behavior to current app state, which can drift over time. Pattern:
define a local frozen tuple at the top of the migration file,
matching the live constants AT TIME OF MIGRATION CREATION ONLY.
Generalizes beyond Phase 2-iv: applies to every future migration,
schema-dump export, frozen API-response fixture, and any other
snapshot artifact whose correctness depends on values at a specific
moment in time.

### Phase 2-iv operational note: empty-UA unknown_endpoint records

Some user_device records may register classify_endpoint_type=
unknown_endpoint with empty device-sip-registration-user-agent and
reg_state=unregistered. These are typically the residue of expired
or anomalous registrations (e.g., Acrobits softphones that registered
against the bare extension slot instead of the canonical 'a'/'i'
suffix slots, then deregistered).

The dispatcher's escape hatch correctly catches these. They surface
via the UNKNOWN_ENDPOINT_USER_AGENT alignment warning for operator
awareness but require no action — Phase 3 is_destination_writable=False
handles them correctly.

Investigated as Phase 2-iv.3; closed no-change.

### Discipline 20: LocalStack KMS Community edition does not persist; use DEV_KMS_BYPASS

LocalStack Community Edition 4.x does NOT persist KMS service state
across container restarts, even with `PERSISTENCE=1` and a named
volume mounted at `/var/lib/localstack`. The persistence config works
for some services (S3, DynamoDB) but KMS state is in-memory only in
the Community edition.

Empirical test (verified 2026-05-18): bootstrap CMK → `docker compose
stop localstack` (graceful) → `docker compose start localstack` →
`aws kms list-keys` returns empty. Every container restart loses all
CMKs and renders prior `encrypted_dek` blobs un-decryptable.

Dev workaround: set `DEV_KMS_BYPASS=1` + `DEV_KMS_FIXED_KEY=<base64>`
in `apps/api/.env`. The encryption helpers branch on these settings
and wrap/unwrap the per-row DEK with the fixed AES-256 key instead of
calling KMS. Encrypted blobs become permanent across restarts.

Production MUST leave both unset/empty — real AWS KMS handles
persistence natively. The bypass code path is narrow (4 functions in
`app/services/encryption.py`, branching at the wrap/unwrap boundary)
and clearly dev-only.

Migration path for existing credentials (wrapped under a since-lost
CMK): `just reseed-credential <uuid>` reads the plaintext OAuth2
payload from stdin and writes a fresh envelope under the current
wrap mode (KMS or bypass). One-shot recovery; future restarts work
without re-encryption when in bypass mode.

## Phase 2-iv.2 ship — Address scope reference normalization (Steps 1-9, 12; Steps 10-11 deferred)

Plan-mode for Phase 2-iv.2 (Address scope reference normalization) was
completed on 2026-05-18 across 6 multi-round audited sections. All
plan-mode artifacts are on disk in `apps/api/scripts/` (gitignored —
personal scratchpad, not part of the canonical doc tree):

- `2iv2_plan_section1.md` — Problem, empirical findings, locked architecture (D1-D10)
- `2iv2_plan_section2.md` — Pydantic + SQLAlchemy + migration shape
- `2iv2_plan_section3.md` — Service-layer integration + derivation algorithm
- `2iv2_plan_section4.md` — Router schemas + PreflightRunDetail extension
- `2iv2_plan_section5.md` — Test plan + parametrize matrices
- `2iv2_plan_section6.md` — Implementation step plan + verification gates

**Architecture (Option γ canonical-address + reference-table)**: every
captured `/addresses` record persists once into `preflight_address`
(canonical), and the new `preflight_address_reference` table stores
N derived rows per address — one per reference scope. The 5 reference
scopes are `domain`, `user`, `device`, `caller_id`, `orphan`. A single
canonical address can carry multiple references (per D5): e.g., one
E911 address shared by a user and two of their devices yields 3
reference rows (one user-scope, two device-scope).

`preflight_address.scope` is now NULL for all new captures — authoritative
scope lives on the reference rows. Migration 015 ALTERed the column
to NULL-allowed; old captured runs retain their pre-2-iv.2 scope values
for Phase 3 data archaeology.

**Delivered scope**:
- 10 architectural decisions (D1-D10 in `2iv2_plan_section1.md`)
- 1 new ORM table (`preflight_address_reference`) with compound CHECK
  enforcing the D4 1:1 row-shape contract + NULLS NOT DISTINCT unique
  index per (run, source, scope, user_ext, device_id) per §2.3 / §2.4
- 1 new Alembic migration (015) — frozen-snapshot literals per
  Discipline 19
- 1 new client method (`list_addresses_all_personal`) wired into
  `start_run` (sends `?show_all_personal=yes`)
- 1 new derivation function (`_derive_address_references`) — pure
  in-memory over capture-time accumulators, no second SQL round-trip
- 1 new module-level helper (`_make_ref`) + 1 inner closure
  (`_try_emit`) for dedup-tracking state
- 1 `_emit_warning` signature extension (`severity` kwarg, backward-compat)
- 1 new Pydantic schema (`PreflightAddressReferenceSchema`) — 9-field
  surface, denormalized FKs omitted per Phase 2-iv `PreflightPhoneSchema`
  precedent
- 1 `PreflightRunCapture` dataclass extension + `_detail_from_capture`
  router extension
- 2 new warning codes: `ADDRESS_REFERENCED_BUT_UNCAPTURED` (severity
  `warning`) + `DUPLICATE_ADDRESS_RECORDED` (severity `info`)
- D9 coexistence: legacy `USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS`
  still fires unchanged from Phase 2-iv position; new derivation
  warnings append to the same `warnings` list
- 50 new collected tests + 3 regression edits → **482 → 532** total
- 10 atomic commits on `phase-2iv2-address-references` branch
  (`d9d7146` → `8147095`) + 1 Step 12 doc commit

**Commit chain**:

| Step | Commit | Title |
|------|--------|-------|
| 1 | `d9d7146` | Migration 015 + ORM class |
| 2 | `e93272b` | Address docstring + 4 sentinel-shape fixtures |
| 3 | `09d66ea` | `list_addresses_all_personal` client method |
| 4 | `10cf4fd` | `_emit_warning` gains `severity` kwarg (backward-compat) |
| 5 | `32a0b26` | `_address_to_row` revision + accumulator lists + 3 regression edits |
| 6 | `bb35212` | `_derive_address_references` + capture-chain wiring (16 algorithm tests) |
| 7 | `04f5014` | `get_run_with_details` populates `address_references` |
| 8 | `8d5fe1a` | `PreflightAddressReferenceSchema` + API response extension |
| 9 | `8147095` | Remaining service-layer end-to-end tests + scope parametrize matrix |
| 12 | (this commit) | Final test suite + documentation |

**Deferred steps 10-11** — see "Phase 2-iv.2 environmental prerequisites"
section below. Live abc capture + cross-domain pre-ship gate against
claude.com.mv require valid Viirtue OAuth credentials, which currently
return `OA051 Invalid_client`. Mock + parametrize coverage at the
algorithm + service + router layers is comprehensive (50 tests across
8 categories per §5.1); the deferred verification gates are about
empirical confirmation against live data, not algorithm correctness.

**Branch state**: `phase-2iv2-address-references` is ready to merge to
`main` pending Step 11 hard-gate clearance. Branch stays open until
valid Viirtue credentials are obtained.

### Phase 2-iv.2 Step 5 schema-side type coupling (audit improvement)

Step 5 had to co-ship a 4th file beyond the 3 the LOCKED spec listed:
`apps/api/app/routers/preflight.py` was edited to relax
`PreflightAddressSchema.scope` from `str` to `str | None`. The new
ORM nullability for `preflight_address.scope` (per D2) propagated to
the API response schema via Pydantic strict validation — without the
schema relaxation, route-level tests reading the response failed on a
NULL scope value.

Audit improvement opportunity for future sub-phases that change an
ORM column's nullability: Section 4 (router-schema spec) currently
focuses on *adding* schemas. It should also catalog existing schemas
that read the same ORM column and need parallel type relaxation when
nullability changes.

### Phase 2-iv.2 Step 9 scope expansion (documented in commit body)

Step 9 was spec'd as "test-only" but landed with two small enabling
changes documented in commit `8147095` body:

1. **1-line app code**: swapped `client.list_addresses(...)` →
   `client.list_addresses_all_personal(...)` in `start_run` per LOCKED
   §3.1. The swap was spec'd into §3.1's annotated diff but deferred
   from the Step 5 wire-in (which only added accumulators + flush).
   The Step 9 test `test_start_run_calls_list_addresses_all_personal`
   cannot pass without it.
2. **`_abc_handler` test helper extension**: added optional
   `addresses_body` override kwarg (default behavior preserved) so
   scope-variant fixtures could supply inline test payloads to the
   shared abcrefrigeration.com handler builder.

### Discipline 21: Case-sensitive exact-match sentinel detection

NetSapiens v2 returns literal sentinel strings inside otherwise
free-form fields. Treat them as case-sensitive exact-match constants;
the source API does not normalize casing or whitespace.

**Observed sentinels across capture passes:**
- Phase 2-iii answer-rule capture: `"Default"` (capital D) as the
  catch-all matcher value
- Phase 2-iv.2 address capture (this phase): `"*"` (single asterisk)
  as the domain-default sentinel on `address.user`; `"address_endpoint"`
  (snake_case literal) as the caller-id register sentinel on
  `address.user`

**Why:** The sentinels are distinguishable from real user-ext values
(`"221"`, `"4000"`, etc.) only by exact-match string comparison.
Lower-casing, stripping, or pattern-matching breaks the discrimination
boundary — `"221"` strip-equals `"221"` always, but `"*"`.strip()
equals `"*"` only by coincidence; the comparison protocol is what
matters.

**How to apply:** Use `==` against a string literal, never `.lower()`
/ `.upper()` / `.strip()` first, never regex/wildcard matching. The
source API returns the literal; the capture layer must do the same.
When the literal differs from the runtime variable name (e.g.,
`"address_endpoint"` literal mapped to `caller_id` scope per D10),
preserve the literal as a constant at the top of the module so the
sentinel is grep-able from the value-side, not just the key-side.

This pattern will continue to appear in future sub-phases as new
NetSapiens endpoints surface additional sentinel shapes.

## Phase 2-iv.2 environmental prerequisites

Live verification (Phase 2-iv.2 Steps 10-11) requires VALID Viirtue OAuth
application credentials. The credentials currently in platform_credentials
(CRED_ID `33706068-86ad-4f46-be9e-6047d87e78cd`) return `OA051 Invalid_client`
from Viirtue's token endpoint, indicating the stored client_id/client_secret
are invalid, stale, truncated, or not the correct OAuth app credentials
(vs admin login credentials).

Recovery when correct credentials are obtained:

1. Verify with curl manually first:
   ```
   curl -i -X POST https://portal.viirtue.com/ns-api/oauth2/token \
     -H "Accept: application/json" \
     -H "Content-Type: application/x-www-form-urlencoded" \
     -d "grant_type=password&client_id=REAL&client_secret=REAL&username=REAL&password=REAL"
   ```
   Expect HTTP 200 with JSON body containing `access_token`.

2. Re-create `/tmp/abc_creds.json` with verified-working values.

3. Re-run reseed:
   ```
   cat /tmp/abc_creds.json | uv run python -m scripts.reseed_credential \
     33706068-86ad-4f46-be9e-6047d87e78cd
   ```

4. Verify end-to-end via test `list_addresses` call.

5. `rm /tmp/abc_creds.json`

6. Then run Step 10 (live abc capture) + Step 11 (cross-domain probe).

Until valid OAuth credentials are obtained, Steps 1-9 are unblocked
(mock-driven by design); Steps 10-11 stay deferred.

### Banked for Phase 3 — Preferred Server Location

NetSapiens platforms run as multi-server clusters. When Phase 3 writes
a domain to the destination, it needs to specify the preferred server.

Requirements:
- Per-domain setting (each domain chooses its server)
- Cascades to all credentials within that domain
- Field on the domain creation API call payload
- Discovery: query destination platform API for available cluster
  nodes, populate as dropdown in tenant UI
- Schema: new column `destination_preferred_server VARCHAR NULL` on
  `domain_mappings` table (Phase 3 migration)
- Fallback: 'No preference' → omit field from API payload
- Open question: which NetSapiens v2 endpoint returns cluster nodes?
  Research needed at Phase 3 design time.

Surfaced 2026-05-18 during Phase 2-iv.2 implementation.

### Phase 3-MVP Step 3 finding: NetSapiens v2 createdomain payload

The first live destination write (`abcrefrigeration.com.myvoip` on
Atlantech, 2026-05-20) corrected the spec's §6.1 `POST /domains`
contract:

- **`reseller` is a REQUIRED field on the create payload.** A
  domain-only payload (`{"domain": ...}`) is rejected — and the
  rejection is an HTTP **404** `{"code":404,"message":"Not Found"}`,
  not the 400 you would expect for a missing field. This 404 is easy
  to misread as a wrong endpoint URL; it is not. The endpoint
  (`POST /ns-api/v2/domains`) is correct.
- **`reseller: "~"`** means "my own reseller" and resolves correctly
  against a reseller-scoped OAuth credential — confirmed: the created
  domain came back with `reseller: "My-VoIP"`.
- **`synchronous: "yes"`** (body field) flips the create from
  202-async to 200-sync — the API blocks until the domain is
  geo-replicated and queryable (Spec §3.5). Worth setting on all
  migration-time creates: it largely removes the need for
  `poll_until_queryable`. The migration writer keeps the poll anyway
  as cheap defense-in-depth (one GET that resolves immediately).
- **The in-domain dial plan is auto-created with the domain.** The
  created domain returned `dial-plan: "abcrefrigeration.com.myvoip"`
  with no separate call. This answers the §1.2.4 banked uncertainty
  ("whether dial_plan create is implicit on domain create") — it is.
  Step 4's `write_dial_plan` should read-first and expect to find the
  domain-named plan already present.

Source: docs.ns-api.com/reference/createdomain + live verification.
The Phase 3-MVP plan §1.2.1 / brainstorm doc should be updated to
reflect the `reseller` requirement.

### Phase 3-MVP Step 4 findings: address / timeframe / dial-rule writes

The Step 4 live write (8 addresses, 1 timeframe, 51 dial rules, 9
users, 2 phone numbers onto `abcrefrigeration.com.myvoip`, 2026-05-20)
surfaced:

- **`timeframe-type` is required on every timeframe create.** A
  payload of `synchronous` + `timeframe-name` + `timeframe-days-of-week-array`
  (no `timeframe-type`) returns 400 `"Missing parameter."`. Adding
  `timeframe-type: "days-of-week"` (or `"always"`) → 200. The
  per-type docs list it only as "optional"; it is not.

- **Address idempotency must key on `emergency-address-id`, not
  `address-name`.** `address-name` is not unique — abc has 7
  addresses all named "ABC Refrigeration". The destination **accepts
  an explicit (replayed) `emergency-address-id`** on create, so the
  destination address id equals the source id. Read-first therefore
  list-matches on `emergency-address-id`, and replaying the id keeps
  domain/user `emergency-address-id` references valid for free (no
  reference resolution needed).

- **Capture gap — `preflight_phone_number` structured columns.** The
  `dest_user` / routing columns came back NULL for abc, but
  `raw_response` carries `dial-rule-translation-destination-user`.
  The phone-number writer falls back to `raw_response`. The Phase 2
  phone-number capture should populate the structured columns;
  until then the writer's fallback is load-bearing.

- **`GET /domains/{d}/dialplans` (the list endpoint) 404s** on
  Atlantech, but `GET /domains/{d}/dialplans/{plan}/dialrules`
  works. The dial-plan writer uses the dialrules sub-endpoint as its
  existence check.

- **DELETE timeframe by name 404s for `days-of-week` timeframes**
  (the id is required); by-name works for `always` timeframes. Not
  load-bearing for migration (no deletes), banked for completeness.

### Phase 3-MVP Step 4 field-mapping follow-up (clean-slate re-verify)

A post-Step-4 field-mapping audit (`scripts/phase3_step4_field_mapping.md`)
found the shipped writers sent only minimal payloads. The follow-up
restored ~28 captured optional fields: address `carrier` /
`ip-address-public`; dial_rule `translation-source-name/-user/-host`
and `matching-from-uri`; user `service-code` + 20 more (E911,
recording-configuration, voicemail block, email-alert block); phone
`dial-rule-parameter` / `-description`.

A **clean-slate re-migration** (domain deleted, all 73 entities
rewritten with the full payloads) succeeded with **zero 400s** —
NetSapiens v2 createuser / createaddress / createdialrule accept the
full optional field set with no additional required fields beyond
those already banked (`reseller`, `timeframe-type`). Spot-checks
confirmed the fields land: user `service-code: system-queue`,
`recording-configuration`, `area-code`, `emergency-address-id`;
address `carrier`, `ip-address-public`; dial_rule source-rewrite
fields. Notes: `dial-rule-matching-from-uri` composite lives only in
`raw_response` (structured column captures the decomposed
`from-user`); `service-code` is empty for standard users (correct)
and `system-queue` for queue-backing users.

### Phase 3-MVP Step 5 findings: device + answer_rule writes

The Step 5 live write (3 devices, 6 answer rules onto
`abcrefrigeration.com.myvoip`, 2026-05-20) surfaced:

- **Devices auto-provision per user and 409 on create.** NetSapiens
  creates a per-user device (abc's are named `{ext}c`) at
  user-creation time. These auto-devices are invisible to
  `GET /users/{ext}/devices` (list returns `[]`),
  `GET /users/{ext}/devices/{device}` (404), and
  `GET /domains/{d}/phones` (empty) — the only signal they exist is
  a **409 "Device already exists."** on POST. `write_device` treats
  409 as `skipped_exists`. All 3 abc writable devices skipped this
  way. Consequence: the source device's MAC / model are NOT bound to
  the auto-created device — a real migration that needs phones to
  auto-provision must PATCH the device afterward (or determine why
  the platform pre-creates it). Device SIP-registration password is
  likewise not migrated (destination generates a random one).

- **A default `"*"` answer rule auto-creates with every user.**
  `write_answer_rule` read-first list-matches on `time-frame`, so a
  source `"*"` rule naturally skips. Source-specific settings on a
  user's `"*"` rule (e.g. abc user 221's rule has `enabled: "no"`)
  are therefore NOT applied — read-first skips, no PATCH. Only
  non-`"*"` rules are created (abc: 1 — user 225's "Night" rule,
  which landed correctly with its `forward-always → aa_` action).
  The 7 answer-rule action sub-objects live only in `raw_response`
  (Phase 2-iii kept them undecomposed) and are copied verbatim.

### Phase 3-MVP Step 6 findings: call_queue + queue_agent writes

The Step 6 live write (4 call queues, 3 queue agents onto
`abcrefrigeration.com.myvoip`, 2026-05-20) surfaced:

- **Call queues auto-create with their backing `system-queue`
  user.** A NetSapiens call queue is a user (service-code
  `system-queue`) plus a callqueue config record. Creating the 4
  queue/park users in Step 4 auto-created all 4 callqueue records —
  `write_call_queue` read-first skips every one. The auto-created
  queues already carry the right `description` and
  `callqueue-dispatch-type` ("Day"/"Ring All", "Park N"/"-"), but
  the source's timeout / max-caller / recording fields are NOT
  applied (read-first skips; a PATCH would be needed for full
  fidelity). Park is the same entity with dispatch-type `"-"` (the
  create enum spells it `"Call Park"`).

- **Queue agents are captured at device granularity.** The source
  `/agents` endpoint returns one row per agent device-suffix
  variant (abc queue 2001: 6 rows across 3 users — `221a/221c/221i`,
  `222c`, `223c/223i`). The migration collapses these to one
  membership per `(queue, user)` and POSTs with the `user@domain`
  form of `callqueue-agent-id` (the createagent endpoint also
  accepts `sip:device@domain`). 3 memberships created for abc.

### Phase 3-MVP Step 7 findings: auto attendant (single-endpoint AA cluster)

The Step 7 live write (1 AA onto `abcrefrigeration.com.myvoip`,
2026-05-20) surfaced:

- **NetSapiens v2 has no separate menu-node or audio-prompt create
  endpoint.** `POST /domains/{d}/autoattendants` carries the whole
  thing: `attendant-name`, `user`, and a nested `auto-attendant`
  (AutoAttendantTier) with `option-0..9/*` routing, fail-case +
  dial-by-ext flags, and child tiers nested recursively under
  `option-N.auto-attendant`. The planned 3-writer split
  (auto_attendant / aa_menu_node / audio_prompt, positions 12-14)
  collapsed to one writer; positions 13-14 are absorbed no-ops.

- **createautoattendant assigns its own `starting-prompt` id.**
  Source `Prompt_200001` → destination `Prompt_100`. The AA cannot
  be addressed by the source prompt id, so read-first idempotency
  list-and-matches on the AA's backing `user`. The AA's `read-path`
  also uses `/attendants/` (not `/autoattendants/`).

- **The AA's `system-aa` backing user must be created explicitly.**
  It is `is_destination_writable=False` (Step 4 skips it);
  `write_auto_attendant` creates it (service-code `system-aa`)
  before uploading the greeting and creating the AA.

- **Audio = greeting upload at the prompt ordinal.** NetSapiens binds
  AA prompt `Prompt_N` to the greeting whose `index` == `N` — the AA
  detail's `audio` block resolves that link. The greetings POST
  auto-assigns slot 1 when `index` is omitted, which leaves the AA
  **silent** (`detail.audio: []`) whenever the dest prompt id is not
  `Prompt_1`. **Fix (2026-05-22):** `_write_greeting` re-fetches the
  source AA detail for a fresh `file-access-url`, downloads the
  binary, and POSTs to `/domains/{d}/users/{user}/greetings` with an
  explicit `index = <dest prompt ordinal>`, then re-reads the AA
  detail to confirm `audio` bound (raises `MANUAL ACTION` if not).
  It must run *after* the AA POST (the prompt id is
  destination-assigned) and runs on both the create and patch paths,
  so a mis-slotted greeting self-heals on re-run. POST fields:
  `{synchronous, index, script, base64_file, encoding, convert:"yes"}`
  — `index` is honoured; `filename`/`ordinal-order` are not.
  createautoattendant itself does NOT support `synchronous`.

This completed the full 14-entity WRITE_ORDER end-to-end: a re-run
skips all 90 mapped entities, `status='completed'`.

### Phase 3-MVP Step 8 finding: per-user voicemail-greeting audio

The Step 7 AA greeting fix exposed a parallel gap on regular users:
the user writer carried `voicemail-greeting-index` correctly but **no
per-user greeting audio was ever uploaded**. Callers reaching anyone's
voicemail heard a system prompt instead of the user's recorded
message. Live probe (2026-05-23, abc on Atlantech): 4 of 5 human
users had a personalized voicemail greeting on the source, 0 had any
greeting on the destination.

Same binding gotcha as the AA: NetSapiens binds the active greeting
via `voicemail-greeting-index` (and the name-recorded equivalents),
which the user writer carries verbatim — but the greetings POST
auto-assigns slot 1 when `index` is omitted, so a source greeting at
e.g. slot 4 (user 4000) would land at slot 1 and dangle the user's
index pointer. The fix mirrors the AA writer: POST with explicit
`index = <source.ordinal-order>` and re-read the destination
greetings list to confirm every source ordinal landed.

New writer `app/services/migration/voicemail_greeting.py`, slotted
into WRITE_ORDER between `device` and `answer_rule`. Behaviour:

- No preflight capture — the source `file-access-url` is
  session-scoped and must be re-fetched live regardless; the live
  list GET returns fresh URLs, so the writer discovers + replicates
  in one pass.
- Replicates the **entire** `/users/{ext}/greetings` collection
  (voicemail greetings, recorded names, custom audio — anything
  stored there) preserving `ordinal-order`. The abc probe shows only
  voicemail greetings, but the generic strategy covers other audio
  kinds without per-type code.
- Read-first idempotency: `skipped_exists` when every source ordinal
  is already on dest; `patched_exists` when uploading only the
  missing slots; `created` when dest was empty.
- A destination greeting at an ordinal **not** present on the source
  is left in place (could be an operator recording — never silently
  clobber). Source-side dangling indexes are faithfully replicated.
- Post-write GET asserts every source ordinal landed; a missing
  ordinal raises `MANUAL ACTION`.

Live verification (2026-05-23, abc on Atlantech):
- user 221: greeting-1.wav, 9s, at slot 1 ✓
- user 222: greeting-1.wav, 2s, at slot 1 ✓
- user 223: greeting-1.wav, 9s, at slot 1 ✓
- user 225: no source greeting, dest empty (correct)
- user 4000: greeting-4.wav, 12s, at **slot 4** ✓ (not auto-slot 1 —
  matches the user's `voicemail-greeting-index=4`)

### Phase 3-MVP Step 8 finding: device rename + operator overrides

Operator policy on abc / Atlantech (2026-05-23): dest devices should
be named bare `<ext>` (not Viirtue's `<ext>c` suffix), use SIP line
**1** (not source's 2), and have push notifications **off** so the
portal device-list icon shows registration status, not a push badge.

The device writer now applies this on every migration:

- **Rename**: source `<ext>c` → dest `<ext>`. The writer GETs the
  target dest path; if missing, proactively DELETEs the
  auto-provisioned ghost `<ext>c` (and any stale prior-name device)
  before POSTing the renamed device. `record_mapping` preserves the
  source name so traceability is intact (`source_entity_id="221c"`,
  `destination_entity_id="221"`).
- **`device-provisioning-line=1`**: hardcoded override applied in
  every payload, regardless of source value. Places the SIP account
  on `device-provisioning-sip-uri-1`.
- **`device-push-enabled="no"`**: hardcoded override. Re-probed —
  with `synchronous: yes`, the PUT persists cleanly; the earlier
  Step 7 docstring note saying otherwise was wrong.
- Both overrides go through the same verify-after-PUT path (raises
  `MANUAL ACTION` on drift).

Outbound proxy — **superseded recon**. The initial "PUT silently
no-ops" finding was a verify-too-soon artifact of the forced-sync
gotcha (§3.5). Re-probed with marker values + 30s polling
(2026-05-23):

| Path | Field | Result |
|---|---|---|
| `PUT /users/{ext}/devices/{name}` | `device-provisioning-overrides` | NOT VISIBLE in 30s — endpoint does not write this field |
| `PUT /users/{ext}/devices/{name}` | `device-provisioning-registration-core-server` | NOT VISIBLE in 30s |
| `PUT /ns-api/v2/phones/{MAC}` (platform-level) | `device-models-overrides-blob` AND `device-provisioning-registration-core-server` | **PERSISTS in 0.3s.** Visible via `/users/{ext}/devices/{name}` and the `/domains/{d}/phones` row for the MAC |

The platform `/ns-api/v2/phones/{MAC}` endpoint is write-capable;
its own GET only returns `{"ndphostname": "..."}` (which is why the
first probe missed the write — the field doesn't echo on the write
endpoint, it reflects on the device-detail GET).

**The field value is a SHORT-NAME, not an FQDN.** The device record
only *references* a provisionable server-profile name; the actual
outbound proxy FQDN is rendered by the portal/NDP module from the
profile's port_tcp / port_tls / postfix-fqdn fields at render time.
The registry of valid names is at `GET /ns-api/v2/phones/servers`
(returns a JSON list of NdpServer objects). For Atlantech, the rkv
primary's short-name is `core1-rkv` and its `device-provisioning-
core-server-postfix-fqdn` is `core1-rkv.uc.atlantech.net`.

Writing the FQDN directly persists on the device record but breaks
the downstream name-to-profile lookup, surfacing as "API failed to
return the outbound proxy" in the Manual/Softphone Settings block
even though the device's `error-reading-from-endpoint-module` flag
remains `"no"` (the endpoint-module read succeeded; the name
resolution after it failed).

Implementation: new
`platform_credentials.provisioning_core_server` column (per
destination credential) — stores the **short-name** that must match
a `name` from `GET /ns-api/v2/phones/servers`. The device writer
calls `_patch_provisioning_core_server` after the main config PUT —
writes to `/ns-api/v2/phones/{MAC}` and polls
`/users/{ext}/devices/{name}` until the field reflects. `MANUAL
ACTION` on poll timeout (30s).

Live verification (2026-05-23, abc on Atlantech):
- user 221: dest device `221` (was `221c`), line=1, push=no,
  core-server=`core1-rkv` → FQDN core1-rkv.uc.atlantech.net ✓
- user 222: dest device `222`, line=1, push=no,
  core-server=`core1-rkv` ✓
- user 223: dest device `223`, line=1, push=no,
  core-server=`core1-rkv` ✓
- user 225 / 4000: no source desk phone, dest empty (correct)

### Phase 2-iv.2 Step 11 finding: per-domain wire-shape variation

Step 11 cross-domain probe (claude.com.mv) surfaced a real wire-shape
variation: abc's domain-default address returns 17 fields;
claude.com.mv's returns 18 (extra: 'domain_default'). Same Viirtue
platform, per-domain variation. Informational only — the D10 algorithm
fix (user='*' sentinel) routes around this correctly. The ABC_FIELDS
probe baseline should include 'domain_default' for future cross-domain
probes.

## Phase 2-iii.5 ship — AA recursive menu-tree capture

Plan-mode for Phase 2-iii.5 (Auto-attendant recursive menu-tree
capture) was completed across 6 sections, then implemented as 10
atomic commits on `plan-2iii5` (a4c5f37 → bd502a0) plus this docs
commit. 597 tests passing (543 baseline + 54 new across 9 categories
A–I). Live-verified against abcrefrigeration.com (Step 10 run
920ae737); cross-domain HARD STOP gate trivially passed against
claude.com.mv (Step 11 — zero AAs configured).

### Commit chain

- Step 1 (a4c5f37): migration 016_preflight_aa_menu_node + ORM +
  Cat I CASCADE smoke test
- Step 2 (9651705): Pydantic AutoAttendantDetail + Audio + Option
  shapes + 3 fixtures + Cat A (6)
- Step 3 (a1fda53): `auto_attendant_detail_path` + client
  `get_auto_attendant_detail` + Cat B (3)
- Step 4 (0b95bf3): `_build_menu_node_row` + `_AATreeFetchFailed`
  + `_KNOWN_AUTO_ATTENDANT_RECURSION_TRIGGERS` constant
- Step 5a (d464fb0): `_walk` algorithm + `_fetch_auto_attendant_tree`
  stub (code only, no tests)
- Step 5b (a71dd7d): Cat C (17) + Cat F walk-emitted (5) + R2-M1
  bug fix (Python-side UUID at construction)
- Step 6 (d5b91e8): `_fetch_auto_attendant_tree` try/except
  wrapper + Cat D (5) + Cat F orchestration (1)
- Step 7 (f23f5ec): `start_run` integration atomic (7 sub-changes
  co-shipped) + Cat E (7) + Cat F missing-prompt (1) + Cat H (3)
  + run-level cross-AA dedup bug fix
- Step 8 (a868b2c): `PreflightRunCapture.auto_attendant_menu_nodes`
  + `get_run_with_details` query block
- Step 9 (bd502a0): `PreflightAutoAttendantMenuNodeSchema` (25
  exposed fields) + `PreflightRunDetail` extension + Cat G (5)

### What shipped

- `preflight_auto_attendant_menu_node` table (30 cols, 4 indexes,
  1 unique constraint `uq_..._run_user_prompt`, self-FK CASCADE,
  `updated_at` trigger). Tree linkage via
  `parent_auto_attendant_menu_node_id` + `parent_option_key`
  satisfies Section 1 D7's tree-reconstruction contract.
- `AutoAttendantDetail` Pydantic model that lifts the
  `auto-attendant` nested container to flat top-level fields
  (matches the ORM column layout). Audio sub-model
  `AutoAttendantAudio`. Per-option model `AutoAttendantOption`
  with polymorphic `destination_user` (user ext OR `[*]` SIP URI
  sentinel per D9 / Discipline 21).
- `_fetch_auto_attendant_tree` async algorithm: per-AA atomicity
  (HIGH #4 — transport/5xx/timeout HARD STOP via
  `_AATreeFetchFailed` exception, partial tree NOT persisted);
  per-AA cycle detection (LOW #12 — `visited` set scoped per
  walk); depth-cap=10 SOFT STOP (R2-L7); run-level cross-AA
  dedup via `captured_node_keys` set (Step 7 bug-fix discovery
  — see finding 4 below).
- 7 new warning codes:
  `AA_MENU_TREE_FETCH_FAILED` (warning),
  `AA_MENU_NODE_NOT_FOUND` (warning),
  `AA_MENU_NODE_CYCLE_DETECTED` (warning),
  `AA_MENU_TREE_DEPTH_LIMIT_REACHED` (warning),
  `AA_MISSING_STARTING_PROMPT` (warning),
  `AA_MENU_NODE_REFERENCES_UNCAPTURED_USER` (warning),
  `AA_OPTION_UNKNOWN_DESTINATION` (info severity per R2-L3).
- `PreflightAutoAttendantMenuNodeSchema` with 25 exposed fields
  per §4.1 LOCKED. 5 omitted (denormalized FKs + audit blob +
  audit timestamp): `tenant_id`, `preflight_run_id`,
  `preflight_domain_id`, `raw_response`, `captured_at`.
- 54 new tests across 9 categories (A: Pydantic shapes; B:
  client paths; C: `_walk` algorithm; D: per-AA atomicity; E:
  service-layer end-to-end; F: warning catalog; G: router
  schema; H: Phase 2-iii coexistence regression; I: ORM
  CASCADE smoke).

### Implementation findings banked

1. **Alembic revision_id 32-char limit.** Project pre-commit
   hook enforces `len(revision_id) <= 32`. Plan-mode IDs that
   exceed this need shortening in-place during implementation.
   Pattern: `git mv` migration file → update `revision: str =
   "..."` literal in the file → raw `UPDATE alembic_version SET
   version_num = '<new_id>'` on BOTH operational `migrator` DB
   AND test `migrator_test` DB (alembic CLI can't resolve an
   orphan id during the rename). Table names are unaffected;
   only the alembic identifier shortens. Phase 2-iii.5 Step 1
   renamed `016_preflight_auto_attendant_menu_node` (38 chars)
   to `016_preflight_aa_menu_node` (26 chars).

2. **Pydantic v2 `model_validator(mode="before")` MRO.**
   Child-class before-validators run BEFORE inherited parent
   before-validators in Pydantic v2 — the OPPOSITE of what
   Section 2 §2.1.3 originally assumed. For `_NSModel`
   subclasses that need both the parent's `_capture_raw` audit
   snapshot AND custom field transformations, the correct
   pattern is to **SHADOW** `_capture_raw` on the child with a
   single method that performs both jobs (snapshot un-lifted
   dict first, then transform). See `AutoAttendantDetail._capture_raw`
   for the canonical example; the docstring documents the
   parent-shadow relationship so the override is discoverable
   from the code.

3. **SQLAlchemy 2.0 `mapped_column(default=...)` fires at flush,
   NOT at `__init__`.** ORM classes that need
   Python-construction-time IDs (recursive tree walks where the
   parent row's `id` must be set before child rows construct so
   they can reference it as their FK) require an `__init__`
   override that calls `uuid4()` when `id` is not passed.
   `server_default=text("gen_random_uuid()")` provides DB-side
   fallback for direct (non-ORM) INSERTs but doesn't help
   Python-side construction patterns. Caught at Phase 2-iii.5
   Step 5b by `test_walk_uses_python_side_uuid_for_parent_linkage`
   failing on `assert None is not None`. Fix lives in
   `PreflightAutoAttendantMenuNode.__init__` (single override;
   the model docstring claim about construction-time IDs is now
   actually true).

4. **D2 cycle detection scope vs D7 unique constraint scope.**
   Section 3 D2's cycle detection (`visited` set, per-AA tree
   scope per LOW #12) and Section 1 D7's unique constraint
   `uq_..._run_user_prompt` (per-RUN uniqueness across all AAs)
   operate at different scopes. When AA-A's recursion target is
   ALSO AA-B's discovery-listed root, AA-A's walk captures
   `(B, PB)` successfully; AA-B's subsequent standalone walk
   attempts the same `(B, PB)` row → IntegrityError. The
   implementation adds a run-level `captured_node_keys:
   set[tuple[str, str]]` parameter to
   `_fetch_auto_attendant_tree`. Early-return if the root key
   is already captured (the subtree is already persisted under
   the first walk's view). Keys recorded ONLY after successful
   `session.add_all` so HARD STOP rollback never leaks entries.
   Surfaced at Phase 2-iii.5 Step 7 by
   `test_start_run_aa_tree_synthetic_multitier_recursion`.
   Section 3 §3.2 algorithm pseudocode could be revised in a
   future plan-mode pass to reflect this finding.

5. **Live verification scripts need explicit
   `await session.commit()`.** `start_run` does NOT auto-commit.
   Test fixtures use transactional rollback so the missing
   commit is invisible there, but live verification scripts
   that observe DB state AFTER `start_run` returns must
   explicitly `await session.commit()` or the run row is rolled
   back when the session closes. Step 10 first attempt was
   uncommitted (run id `35290e12-...` never persisted); second
   attempt with explicit commit persisted as run id
   `920ae737-4fd4-4f1f-b56e-c9537c93c6d4`. Pattern for future
   live-verification scripts: always commit after the service
   call.

6. **Step 11 cross-domain coverage gap.** claude.com.mv has
   ZERO AAs configured. Cross-domain wire-shape validation is
   trivially-PASS for AA detail responses, but live validation
   of multi-level recursion, cycle detection, depth-limit
   firing, and the D11 speculative `"to-attendant"` trigger
   remains synthetic-fixture-only. The first real customer
   migration with non-trivial AAs (multi-tier menus, parking,
   cross-AA transfers) will be the empirical test. D11's
   whitelist + verbatim capture + `AA_OPTION_UNKNOWN_DESTINATION`
   warning ensure graceful degradation under unexpected wire
   shapes — unknown values are captured verbatim, surfaced as
   info-severity warnings, and treated as leaves. The
   `_KNOWN_AUTO_ATTENDANT_RECURSION_TRIGGERS = {"to-attendant"}`
   constant has the R2-L10 update protocol documented inline
   for when a new trigger value surfaces.

### Disciplines verified

- **Discipline 11 (capture verbatim + raw_response):** honored
  in every menu node via the shadow `_capture_raw` pattern;
  un-lifted `auto-attendant` container preserved in
  `raw_response` JSONB.
- **Discipline 21 (case-sensitive exact-match sentinel
  detection):** honored in the `[*]` SIP URI sentinel skip on
  `to-user` option dispatch + `*` wildcard handling in
  `time-frame` field passthrough.

### Banked for future phases

- **Phase 3.6 (AA write to destination)** depends on this phase
  being shipped — now satisfied. Phase 3 reads menu nodes via
  the `parent_auto_attendant_menu_node_id` + `parent_option_key`
  linkage; no `raw_response` parsing required for tree
  reconstruction (the three-key ORDER BY at §3.6.2 produces
  deterministic tree-walkable output).
- **`audio_file_access_url` is session-scoped per D10.** Phase 3
  must re-fetch detail for a fresh URL before binary download;
  the captured URL is for audit only, not for direct download
  hours/days later.
- **`is_destination_writable` for `auto_attendant` variant
  remains False** pending Phase 3 AA write implementation.
  Comment at `preflight.py:204` updated in Step 7 to reflect
  the dispatch is now enabled at the capture side but the
  writable flag still gates on Phase 3.

### Phase 3-MVP live finding: AA shell from v2 API is portal-incompatible

Live-surfaced on Atlantech myvoip.mv → myvoip.myvoip 2026-05-25.
The AA writer's `POST /autoattendants` creates a shell that the
NetSapiens v2 API can read and update, but the destination
portal's Attendant Designer cannot OPEN. Confirmed empirically:
a portal-created sibling AA on the same domain opens fine; the
v2-API-created AA's click handler is silently inert (no network
request, no console error). The portal's edit form endpoint
also returns 503 on POST.

**State delivered by the writer** (verified via `GET
/autoattendants/{aa_user}/{prompt}` after re-run with the
fd4502e / e3a9e5a / 47f126d hotfixes):

- AA shell exists with correct `attendant-name`, `user`,
  `starting-prompt`, `time-frame`.
- Greeting binary uploaded to the AA backing user at ordinal
  matching the AA prompt — `detail.audio` block populates with
  `filename`, `ordinal-order`, `file-access-url`.
- `auto-attendant` block has only sparse fields
  (`3/4/5-digit-dial-by-extension`, empty `no-key-press` /
  `unassigned-key-press`) — no menu-node structures for any
  digit. This is what the portal Designer's JS can't render.

**Operator MANUAL ACTION required per AA, post-migration:**

1. Delete the v2-API AA from the destination portal (the row
   IS visible in the AA list — only the click-to-edit fails).
2. Create a fresh AA in the portal's Designer with the same
   name, user, and starting-prompt. The uploaded greeting
   appears in the greeting-picker dropdown — select it.
3. Configure keypad options by hand from the migration's
   structured `report.warnings` (the `option-N` →
   destination-application routes are captured per AA).

**Banked for proper fix (Bug 2-companion):**

- The fix is to mirror the portal-create flow's payload shape
  in the writer — POST whatever menu-node sub-resource the
  portal does on AA creation. Requires capturing the portal's
  AA create form payload from the Network tab during a manual
  create. The same probe also captures the `to-callqueue`
  `button_resp` shape needed for the `_button_resp` mapper
  (Bug 2: per-AA portal menu writes return 503 because the
  writer sends `sip:start@to-callqueue` instead of whatever
  the portal actually expects). Two fixes, one probe session.
- Until that lands, every migrated AA needs the manual
  recreate step above. Document in OPERATIONS at customer
  handoff time.

### Phase 3-MVP probe results 2026-05-26 — AA portal create flow

Live probe on Atlantech `myvoip.myvoip` captured the portal's
**AA shell create payload** at `POST /portal/attendants/add`:

```
_method=POST
data[Attendant][starting]=new
data[Attendant][start_action]=new
data[Attendant][name_changed]=1
data[Attendant][name]={display-name}
data[Attendant][createuser]=1
data[Attendant][extension]={backing-user-ext}
data[Attendant][time_frame]={tf-label-with-parens}
data[Attendant][intro_enabled]=0
```

Response: `302` → `/portal/attendants/edit/{ext}@{domain}/Prompt_{NNN}`
(portal auto-assigns the prompt id; redirect URL surfaces it).

**Critical:** `createuser=1` makes the portal create BOTH the
backing user AND the AA shell in a single POST. This is the
step the v2-API writer is missing — the v2 API creates the
backing user via `POST /users` and the AA via `POST
/autoattendants` (two separate calls), neither of which
populates the menu-node defaults the portal's Designer JS
expects (sparse `auto-attendant` block → click-no-op).

**Bug 2 finding from same probe** (shipped in 3e2e2ce): the
portal expects `button_resp = sip:start@call-queuing` for a
`to-callqueue` destination, not `sip:start@to-callqueue` (what
the catch-all formerly emitted). 503 root cause.

**Next-session refactor plan (AA-shell incompat fix):**

1. Add `create_aa_shell()` to `aa_portal_writer.py` that
   POSTs to `/portal/attendants/add` with the captured payload
   shape and parses the `Location` redirect to extract the
   portal-assigned `Prompt_NNN`.
2. In `auto_attendant.py:write_auto_attendant`, replace the
   v2-API `POST /autoattendants` (+ backing-user `POST /users`)
   with `portal_writer.create_aa_shell()` when the portal
   writer is configured. Fall back to the v2 API path with a
   WARNING when the portal writer is unset (degrades to the
   current behavior — caller manually completes setup).
3. Update tests: mock the `/add` POST + 302 redirect, assert
   the parsed prompt id is what subsequent `_write_greeting` /
   `_write_menu` use.
4. Bonus: `createuser=1` makes the AA backing user a portal-
   editable user too, which fixes the orphaned-user side
   effect of the current v2-API approach.

The 2026-05-25 / 2026-05-26 manual-recreate workaround stays
documented for migrations that ran before this refactor lands.
