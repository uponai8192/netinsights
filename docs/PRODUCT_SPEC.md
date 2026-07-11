# NetSapiens Migration Tool — Product Spec

**Product name:** NetSapiens Migration Tool
**Product owner:** UponAI
**URL:** https://netsapiens.uponai.com
**Brand presentation:** UponAI-branded SaaS product (UponAI logo, palette, typography from uponai.com)
**Document version:** 1.0 (Phase 1 brief)

---

## 1. Mission

Give VoIP operators a safe, repeatable way to migrate a NetSapiens tenant (domain, users, devices, routing, etc.) from one NetSapiens platform to another — without breaking phones, losing data, or guessing what will happen before they commit.

The product is sold as a paid SaaS by UponAI. Clients are invited by an UponAI admin, run their own migrations inside an isolated workspace, and pay UponAI for the service.

---

## 2. Users and roles

### 2.1 UponAI Admin
- Logs into an admin console at the same domain.
- Sees every tenant workspace.
- Invites new clients by email.
- Can impersonate-view (read-only) any tenant workspace for support.
- Sees every audit log entry across the platform.
- Cannot run a migration on a client's behalf in Phase 1 (clients run their own).

### 2.2 Tenant User
- Receives an email invite from UponAI Admin.
- Signs up, lands in their isolated workspace.
- Manages their own NetSapiens credentials, domain mappings, and migrations.
- Sees only their own audit log.
- Phase 1: one user per tenant. Phase 5+: invite teammates into the same workspace.

### 2.3 Tenant workspaces
- Each client gets a single workspace with a unique workspace ID.
- All data (credentials, migrations, audit logs, mappings, checkpoints) is scoped to the workspace via `tenant_id` on every row.
- Tenant isolation is enforced at the application layer on every query. No tenant ever sees another tenant's data.

#### 2.3.1 Default end-user password

Each tenant workspace configures a single password that will be set on every
end-user account during migration. Default value is `Welcome1`. Tenants can
change this in their workspace settings at any time; the new value applies
to migrations run after the change.

End users do not have to change this password on first login — they can keep
it if they choose, though the tenant is free to communicate that as a
recommendation through their own onboarding channels.

This is a deliberate design choice driven by a platform constraint: NetSapiens
does not expose retrievable user passwords through its API, so migration
cannot preserve original passwords. Every migrated user must have their
password reset to a known value. A single tenant-controlled default is the
simplest model that lets the tenant communicate the new password through
their existing channels (welcome email, printed onboarding sheet, in-person
handoff).

Force-change-on-first-login is intentionally not implemented in this build.
The shared-default-password leak risk is mitigated by tenants communicating
the default through controlled channels and rotating where appropriate; the
friction cost of forcing every migrated user to change a password at first
login was judged higher than the security benefit for this product's expected
user base (small-operator VoIP customers, often non-technical).

Future expansion to auto-generated or CSV-uploaded passwords, or to a
tenant-configurable force-change toggle, is deferred to a future phase
pending operator request. The current implementation is a single text value
per tenant.

**Storage:** the password is stored in plaintext on the `tenants` table
(see `DATA_MODEL.md` § 2.1). This is intentional — the value is shared
knowledge by design (the tenant chose it, intends to communicate it to end
users, and will know it themselves), so envelope-encrypting it would add
complexity without a meaningful threat-model gain. By contrast, *platform
API credentials* are encrypted at rest via KMS envelope encryption
(`platform_credentials`, see `DATA_MODEL.md` § 2.4 and `ARCHITECTURE.md`
§ 4) because those are genuine secrets that an attacker could use to
impersonate the tenant against NetSapiens.
---

## 3. Core user journey

A complete migration runs through these gates, in order. Each gate requires explicit user action — no auto-advance.

```
INVITE → SIGNUP → ADD CREDENTIALS → CONFIGURE MAPPINGS →
PRE-FLIGHT → DRY-RUN → REVIEW DIFF → COMMIT → COMPLETE → CLEANUP
```

### 3.1 Invite
- Admin enters client name + email in admin console.
- System sends invite email with signup link (single-use, expires in 7 days).
- Audit log: `invite_sent`.

### 3.2 Signup
- Client clicks link, lands on signup page.
- Enters name, password (with strength requirements), accepts ToS.
- Workspace is auto-provisioned on first login.
- Audit log: `tenant_created`, `user_signed_up`.

### 3.3 Add credentials
- Client adds **source platform** credentials (NetSapiens API key, base URL, OAuth client ID/secret if applicable).
- Client adds **destination platform** credentials (same fields).
- System validates each credential set immediately by calling a known-safe NetSapiens endpoint (e.g., `/ns-api/v2/users/me` or equivalent). Stores result.
- Credentials are encrypted at rest using AWS KMS envelope encryption. Plaintext never touches the database or logs.
- Audit log: `credentials_added` (with masked values), `credentials_validated`.

### 3.4 Configure domain mappings
- Client lists the source domain(s) they want to migrate.
- For each source domain, they specify:
  - **Destination domain name** (same name? Different name? They tell us.)
  - **Postscript handling**: same as source, or override with a new postscript (e.g., source uses `.mv`, destination needs `.myvoip`).
  - **Per-domain notes** (free text).
- Mappings are saved per workspace.
- Audit log: `domain_mapping_created`, `domain_mapping_updated`.

### 3.5 Pre-flight check
- Client picks domains to pre-flight (single or multi-select for bulk).
- System runs read-only checks against both platforms:
  - API keys still valid on both sides.
  - Source domain exists and is readable.
  - Destination domain status (does it exist? Is it empty? Will we conflict?).
  - Source counts: users, devices, DIDs, answer rules, time frames, auto attendants, call queues, contacts, blocked numbers, MoH, etc.
  - Destination capacity: license counts vs. source counts.
  - Anything in source the destination won't support (flagged).
- Pre-flight runs in seconds. Result is a dashboard view: green checks, yellow warnings, red blockers.
- Red blockers prevent advancing to dry-run.
- Audit log: `preflight_started`, `preflight_completed` (with summary).

### 3.6 Dry-run
- Client picks domain(s) to dry-run.
- System executes full migration logic with **all destination writes simulated**. Reads from source are real; writes to destination are intercepted and logged, never sent.
- Output: a complete diff report showing every entity that would be created, updated, or skipped on the destination, with the full payload that would be sent.
- The report includes:
  - Entity counts (e.g., "Would create 47 users, 52 devices, 23 answer rules").
  - Full per-entity preview with source values, transformed values (after domain remap and rules applied), and destination action (create/update/skip).
  - Conflicts and warnings (e.g., "User extension 1001 already exists on destination").
- Dry-run takes roughly as long as a real migration (it makes the same reads).
- Client must explicitly approve the dry-run report before commit is unlocked.
- Audit log: `dryrun_started`, `dryrun_completed`, `dryrun_approved`.

### 3.7 Commit (real migration)
- Client clicks the commit button. Confirmation modal: "This will write live data to the destination platform. Type the destination domain name to confirm."
- Migration runs as a background job (Celery worker). Client sees a live progress view:
  - Current phase (e.g., "Creating users — 23 of 47").
  - Per-entity success/fail counts.
  - Rolling event log.
- Each successful entity write is checkpointed. If the job dies, it resumes from the last checkpoint on retry — no double-creates.
- On any non-recoverable failure, the migration pauses, surfaces the error, and offers retry / skip-this-entity / abort options.
- Audit log: `commit_started`, `entity_created`, `entity_updated`, `entity_skipped`, `entity_failed`, `commit_paused`, `commit_resumed`, `commit_completed`, `commit_aborted`.

### 3.8 Complete
- On successful commit, client sees a summary: counts, duration, any warnings, downloadable migration report (JSON + human-readable PDF).
- In-app notification: "Migration complete for {domain}."
- Client can view full audit log filtered to this migration.

### 3.9 Cleanup
- Client may delete their stored API credentials. Big red button, confirmation required.
- Deletion is real (encrypted blob removed) but the audit log entry of "credentials existed and were deleted" is permanent.
- Client may also delete the migration record itself; audit log entry remains.
- Audit log: `credentials_deleted`, `migration_archived`.

---

## 4. Migration modes

### 4.1 Single-domain mode
- Client selects one domain, runs through pre-flight → dry-run → commit for that one domain.
- Default mode. Used for testing, small migrations, troubleshooting.

### 4.2 Bulk mode
- Client selects multiple domains (or "all source domains").
- Pre-flight runs across all selected domains, produces a per-domain status grid.
- Dry-run runs sequentially per domain, produces a stacked report.
- Commit runs domains sequentially by default. (Phase 2+: configurable parallelism with a sane default like 2 concurrent domains.)
- A failure in one domain pauses that domain only, does not block others.

Both modes share the same engine. Bulk is single-domain looped with a queue and a dashboard.

---

## 5. Migration rules (what we do with the data)

These are platform-wide rules, hardcoded in the engine, not per-tenant configurable in Phase 1. Document as `MIGRATION_RULES.md` once we hit code.

### 5.1 SIP credentials
- **SIP auth user, SIP auth password, SIP user** are read from source device records and written to destination devices **exactly**. No regeneration, no transformation.
- This is what allows physical phones to re-register against the new platform without manual reconfiguration.

### 5.2 MAC addresses
- The MAC address field is read from source device records and written to destination device records (so the data is preserved).
- However, the destination device is created with **provisioning binding suppressed** — the new platform must not attempt to push config files to those MACs.
- This prevents the new platform from blasting wrong provisioning templates at live phones during/after migration.

### 5.3 User passwords
- All migrated user portal passwords are set to `Welcome1` on the destination.
- Each user record is created with `force_password_change_on_first_login = true`.
- Source passwords are never read or copied.

### 5.4 Domain remapping
- If client configured a destination domain name different from source, all internal references (users, devices, dial plans, answer rules) are rewritten to point at the destination domain name during the transform step.
- If client specified a postscript override (e.g., `.mv` → `.myvoip`), the engine replaces the postscript on every relevant field.

### 5.5 Entity dependency order
The engine writes destination entities in dependency order:
1. Domain (if creating)
2. Sites
3. Time frames
4. Users
5. Devices (with SIP creds, MAC suppressed for provisioning)
6. DIDs / phone numbers
7. Emergency addresses
8. Answer rules
9. Call queues
10. Auto attendants
11. Contacts, blocked numbers, MoH, connections, addresses

Captured in detail in `NETSAPIENS_API_SPEC.md` § Entity Relationships.

### 5.6 Skipped data (Phase 1)
- Voicemail audio files
- Call detail records (CDRs)
- Webhook subscriptions
- OAuth refresh tokens

These are flagged in pre-flight as "not migrated" so the client knows.

---

## 6. Notifications (Phase 1: in-app only)

In-app notification bell shows:
- Pre-flight completed (success / blocked)
- Dry-run completed
- Commit completed (success / paused / failed)
- Credentials about to expire (if NetSapiens API keys have known expiration)
- Admin announcements (UponAI → all tenants)

Email notifications: deferred to Phase 5.

---

## 7. Audit trail

Every action by every user (admin or tenant) is logged. Immutable. Append-only.

Each entry: `timestamp`, `actor_id`, `actor_role`, `tenant_id`, `action`, `target_type`, `target_id`, `before_value`, `after_value`, `ip_address`, `user_agent`.

Visible to:
- The tenant: their own log only, filterable by date/action/migration.
- UponAI admin: all logs, filterable by tenant.

Export to CSV available for both.

---

## 8. Screens (Phase 1 inventory)

### Tenant-facing
1. **Login / signup** (signup gated by invite token)
2. **Dashboard** — list of recent migrations, quick-start, alerts
3. **Credentials** — add/view/delete source and destination credentials
4. **Domain mappings** — configure source → destination mappings, postscripts
5. **New migration wizard** — pick mode (single/bulk), pick domains, advance through gates
6. **Pre-flight result view** — green/yellow/red dashboard
7. **Dry-run report view** — full diff, per-entity expandable, approve button
8. **Commit progress view** — live, with retry/skip/abort
9. **Migration complete summary** — counts, downloadable report
10. **Audit log** — filterable, exportable
11. **Account settings** — name, password, profile

### Admin-facing
1. **Admin dashboard** — list of tenants, recent activity
2. **Invite client** — form to send invitation
3. **Tenant detail view** — read-only impersonation of a tenant's workspace
4. **Global audit log** — all tenants
5. **Admin settings** — manage other admins (Phase 2)

---

## 9. Out of scope for Phase 1

These are real product needs but not Phase 1:

- Billing / payment integration (Stripe) — Phase 2
- Multi-user tenant workspaces (invite teammates) — Phase 5
- Email notifications — Phase 5
- White-label option for resellers — Phase 6+
- Migration from non-NetSapiens platforms — not planned
- Reverse migration (new → old rollback) — not planned, but audit log supports manual reconstruction
- Voicemail audio file migration — Phase 3+
- CDR / call history migration — Phase 3+
- API for clients to trigger migrations programmatically — Phase 4+
- Scheduling migrations for off-hours — Phase 4+

---

## 10. Success criteria for Phase 1

We ship Phase 1 when:

1. UponAI admin can invite a client by email; client receives, signs up, lands in workspace.
2. Client can add valid source + destination credentials and have them validated.
3. Client can configure a domain mapping with postscript override.
4. Client can run pre-flight on a domain and see meaningful counts/blockers.
5. Client can run dry-run on a domain and see a complete diff report — without any writes hitting the destination.
6. Client can commit a real migration of one domain end-to-end:
   - Domain, sites, time frames, users, devices (with SIP creds + suppressed MAC provisioning), DIDs, answer rules, call queues, auto attendants migrated successfully.
   - Phones re-register on the destination without manual intervention.
   - All migrated users can log in with `Welcome1` and are forced to change password.
7. Client can resume a commit from checkpoint after a forced kill.
8. Client and admin can both see the full audit trail.
9. Client can delete their credentials post-migration.
10. The whole thing is hosted at https://netsapiens.uponai.com on AWS, branded as UponAI.

A successful real-world migration of one of Jody's existing NetSapiens domains (production data, real phones) is the acceptance test.
