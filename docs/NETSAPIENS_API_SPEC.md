# NetSapiens REST API — Findings Spec

Knowledge extracted from a prior NetSapiens migration codebase. Captures everything the old code learned about the live API: endpoints, request/response shapes, auth, pagination, and the workarounds it had to ship to survive real data. Code from the old repo was not copied; behaviors are described as spec.

Use this as the single source of truth when rewriting a client from scratch.

---

## 1. Auth

### 1.1 OAuth2 password grant (preferred for writes)

- **Token endpoint**: `{baseUrl}/ns-api/oauth2/token` (some deployments expose `/oauth2/token` directly).
- **Grant type**: `password`.
- **Request encoding**: `application/x-www-form-urlencoded`.
- **Body fields**:
  - `grant_type` — literal `"password"`
  - `client_id`
  - `client_secret`
  - `username` — NetSapiens portal user
  - `password`
- **Response shape** (per v45 OpenAPI `AccessToken` schema):
  ```
  { access_token, refresh_token, token_type, expires_in,
    client_id, apiversion,
    user, login, username, displayName, user_email, uid,
    domain, territory, site, group, department,
    scope }
  ```
- **`scope`, `domain`, `territory` are returned directly on the token response** — read them here for scope detection rather than round-tripping to a `~` endpoint just to learn the principal's visibility (see §1.5).
- **Trim** the `access_token` before use — trailing whitespace has been observed.
- **Lifetime**: short. Cache per-client and refresh on demand via a `getAccessToken()` callback. The OpenAPI defines a refresh-token grant; the old code did not implement it and just re-ran the password grant when needed.
- **Errors**: non-2xx from the token endpoint should be surfaced with the response body (truncate to ~500 chars). A 2xx with no `access_token` is also an error.

### 1.2 API key (preferred for source/read access)

- **Type**: server-to-server bearer token, not user-scoped.
- **Header**: `Authorization: Bearer {apiKey}`.
- Trim whitespace from the key before use.
- The key carries its own scope tier (set at creation in admin UI: Office Manager / Reseller / Super User), plus optional read-only flag and IP restriction. Read it via `GET /apikeys/~` — see §1.5.
- Often has broader visibility than an OAuth password-grant token (see Gotcha #5).

### 1.3 Credential precedence in the old wrapper

- If an OAuth token provider is configured → use it.
- Otherwise → fall back to API key.
- Source (read) side typically used API key; target (write) side used OAuth password grant.

### 1.4 Where credentials lived

In the old app, credentials came from three tiers (most-specific wins):

1. Per-workspace connection row, encrypted in a `platform_connections` table, decrypted at runtime.
2. Global `netsapiens_settings` row (legacy single-tenant fallback).
3. Environment variables:
   - `NETSAPIENS_SOURCE_BASE_URL`
   - `NETSAPIENS_SOURCE_API_KEY`
   - `NETSAPIENS_TARGET_TOKEN_URL`
   - `NETSAPIENS_TARGET_CLIENT_ID`
   - `NETSAPIENS_TARGET_CLIENT_SECRET`
   - `NETSAPIENS_TARGET_USERNAME`
   - `NETSAPIENS_TARGET_PASSWORD`

These names are recorded for continuity; a rewrite should choose its own naming.

### 1.5 Scope detection and the `~` (tilde) endpoints

Before running a sync, determine the principal's actual visibility — don't probe-and-compare. Two paths:

**OAuth bearer token**: read `scope`, `domain`, `territory` directly off the token response (§1.1). The full user object is also available via:
- `GET /ns-api/v2/domains/~/users/~` — `GetMyUser`. Returns the User record for the principal, including `user-scope`.
- `GET /ns-api/v2/domains/~` — `GetMyDomainInfo`. Returns the home-domain context.

**API key**: the token-response trick doesn't apply. Use:
- `GET /ns-api/v2/apikeys/~` — returns the key's configured scope tier, read-only flag, and IP restriction.

**JWT auth (rare in migration contexts)**: `GET /ns-api/v2/jwt` returns the parsed claims of the current JWT. Not applicable to OAuth bearer tokens or API keys.

**`user-scope` enum** and the visibility it grants:

| Scope | Visibility |
|---|---|
| Super User | Full cluster (all resellers/domains) |
| Reseller | Domains under that reseller; cannot use `*` wildcard for all-domain enumeration — must enumerate explicitly |
| Office Manager | The principal's own domain only |
| Site Manager | A single site within a domain |
| Basic / Simple / Advanced User, Call Center Agent, Call Center Supervisor | Effectively self-only on most list endpoints |
| NDP / No Portal | Device-only; no portal/API surface |

**Pre-sync gate**: read scope, branch on it (Super/Reseller can enumerate; Office Manager → single domain; lower → refuse and log loudly). Optionally cross-check against `GET /domains/{domain}/users/count` (§4.1) before paging — fails fast if pagination would hide records, and disambiguates "the token can't see them" from "I forgot to set `limit`".

NetSapiens does not model OAuth-style space-separated scopes the way Google/Auth0 do. Scope is an attribute of the bound user, returned as a single `scope` value in the token response.

---

## 2. Base URL & multi-tenancy

### 2.1 Canonical base URL

- Canonical form: `https://{hostname}/ns-api/v2`.
- The old wrapper normalized whatever the operator entered: strip a trailing `/`, strip a trailing `/ns-api/v2` (if present), strip a trailing `/` again. Result: scheme + origin (no path). Every request then appends `/ns-api/v2{path}`.
- Token URL is derived by removing `/ns-api/oauth2/token` or `/oauth2/token` from the configured token endpoint.
- Examples that all collapse to `https://portal.example.com`:
  - `https://portal.example.com/ns-api/v2/`
  - `https://portal.example.com/ns-api/v2`
  - `https://portal.example.com/`
  - `https://portal.example.com`

### 2.2 Multi-tenancy model

- Tenancy is path-scoped: nearly every endpoint takes `{domain}` as a path parameter.
- Domain values are URL-encoded in the path; literal dots and colons inside domain names are passed through, not double-escaped.
- Visibility is determined by the OAuth scope or the API key's authorization. A token may successfully `GET /domains` and yet not see every user inside a domain it can list (see Gotcha #5).

### 2.3 Domain renaming convention (per-tenant mapper)

The prior migration codebase encoded a fixed `.mv` → `.myvoip` postfix
substitution as the domain rename strategy (e.g., `myvoip.mv` →
`myvoip.myvoip`, `example.com` → `example.com.myvoip`). This is explicitly
out of scope for this tool. Domain renaming is driven entirely by per-tenant
configuration stored in the `domain_mappings` table (see `DATA_MODEL.md`
§ 2.5; UI is built in Phase 1.5).

Each row defines one source-to-destination domain rewrite for one tenant:

- `source_domain` — domain name as it exists on the source platform
- `destination_domain` — domain name to use on the destination platform
- `same_domain_name` — boolean shortcut; when `true`, `destination_domain`
  mirrors `source_domain` exactly and no rewrite is performed
- `source_postscript` — postfix string to strip from the source domain
  when applying an override (e.g., `.mv`); nullable
- `destination_postscript` — postfix string to append after stripping
  (e.g., `.myvoip`); required when `postscript_strategy = 'override'`,
  nullable otherwise
- `postscript_strategy` — independent of domain rename itself; governs
  whether postscript handling is preserved, overridden, or skipped (see
  `PRODUCT_SPEC.md` § 3.4)
- `notes` — free-text rationale for audit/review

The migration engine resolves the destination domain by looking up the active
(non-soft-deleted) `domain_mappings` row for `(current_tenant_id, source_domain)`.
If no mapping exists, pre-flight fails with a blocker. The engine does **not**
infer a destination domain from source text under any circumstance — no regex
substitution, no postfix swap, no fallback heuristic. A tenant migrating
between the legacy `.mv` and `.myvoip` platforms must explicitly configure
`source_postscript = '.mv'`, `destination_postscript = '.myvoip'`, and
`postscript_strategy = 'override'`; the engine treats this as data, not policy.

**Implications for entity rewrites.** Any entity field that embeds a domain
reference (e.g., `user@domain` identifiers, SIP authentication usernames, dial
rules referencing other domains, contact backlinks) must be rewritten using
the resolved destination domain, never by string substitution against an
assumed pattern.

---

## 3. Common headers & conventions

### 3.1 Headers

- `Accept: application/json` on every request.
- `Authorization: Bearer {token-or-apiKey}`.
- `Content-Type: application/json` on POST/PUT requests with a body.

### 3.2 Query parameter idioms

- Pagination: `limit` (page size — **server default is 50**, pass it explicitly so behavior is deterministic) and `start` (0-indexed offset, NOT a since-filter).
- `show_all_personal=yes` — required on a few list endpoints (notably `/domains/{domain}/addresses`) to include user-scoped rows. Without it, only domain-level rows come back.

### 3.3 Response envelope

The same logical "list" endpoint may return any of these shapes, depending on entity and version:

- A bare array: `[ {...}, {...} ]`
- An entity-named wrapper: `{ "users": [ {...} ] }` or `{ "domains": [ {...} ] }`
- An object map keyed by ID: `{ "user1": {...}, "user2": {...} }`
- A generic wrapper: `{ "data": [...] }`, `{ "items": [...] }`, `{ "results": [...] }`

A robust client should look up entity-named keys first, then `data` / `items` / `results`, then fall back to scanning object values for the first array. When the response is an ID-keyed object map, the client should synthesize a stable identifier field (the old code attached it as `__collectionKey`) so callers don't lose the key.

### 3.4 Empty body after 2xx

DELETE and some minor writes return 200 (or 204) with an empty or whitespace-only body. Treat that as success and return `{}`. Do not try to JSON-parse an empty body.

### 3.5 `synchronous: "yes"` is geo-replication timing, not a job queue

Every POST/PUT in the old migration code included `synchronous: "yes"` in the body. The semantic, per the v45 `Synchronous` schema description, is **read-after-write consistency**, not job scheduling:

- `synchronous: "yes"` → 200 OK. Write committed locally, geo-replicated, read-back-verified before the response returns.
- `synchronous: "no"` (or omitted) → 202 Accepted. Write accepted at the local node; replication and cross-node read-availability are eventual.

Three implications for clients:

1. **202 is terminal, not pending.** No `Location` header is defined on any 202 response. There is no `/jobs`, `/tasks`, or status-polling endpoint anywhere in v45. The 202 is the entire contract — to confirm, re-GET the entity (subject to the same eventual-consistency window).
2. **There are no bulk endpoints.** No `/batch`, `/bulk`, `/import`, `/export`. Every write is one entity at a time; sync mode and async mode both write one row. The only operational lever for higher throughput is concurrency, not batching.
3. **Three buckets** (the OpenAPI documents the flag explicitly on only ~45 of ~270 write endpoints; the rest are under-documented but the platform's per-write convention applies):
   - **Toggleable** (~13 endpoints, both 200 and 202 documented): domains, users, devices, call queues, agents, MOH, dial rules, dial policies. Trust the contract.
   - **Forced sync** (200 only): auth flows (`/tokens`, `/apikeys`, `/jwt`), TTS-mode media uploads, ID-generating creates (auto attendants, contacts, addresses), `/backup`, message/email/meeting creates, real-time call ops, voicemail mutations.
   - **Default async** (202 only documented): most UPDATE and DELETE operations. Sending `synchronous: "yes"` empirically still works on these; treat both 200 and 202 as success in the retry layer.

A rewrite should keep `synchronous: "yes"` as the default — for read-after-write integrity, not just retry-friendliness.

---

## 4. Pagination conventions

- Offset-based, with `limit` and `start` query params. `start` is a pagination cursor — NOT a since-filter.
- **Server default `limit` is 50** (per v45 OpenAPI). The old wrapper used 500, which worked because the server tolerates large `limit` values, but the documented default is 50; always pass `limit` explicitly so behavior is deterministic across deployments.
- No total-count header. No next-cursor token. No `has_more` flag. No `Link`-header pagination.
- Stop iterating when a page returns fewer items than `limit`.
- Apply a hard upper bound as a runaway-loop guard (the old code used 200 pages).
- After fetching each page, run the collection-extraction logic (§3.3) — different endpoints use different envelopes.

### 4.1 `/count` endpoints for sanity-checking

Most listable entities expose a `/count` sibling (e.g., `/domains/{d}/users/count`, `/domains/{d}/callqueues/{q}/agents/count`). Use it to cross-check expected vs. fetched counts on the first page — this disambiguates "the token can't see them" (scope, §1.5) from "I forgot to set `limit`" (default-50 truncation). For domains specifically, `GET /domains/{d}/count` is repurposed as an existence check (200 = exists, 404 = does not exist; see §6.1).

### 4.2 No server-side `modified-since` filter exists

There is no `modified-since`, `if-modified-since`, `updated-after`, or equivalent on any config-entity list endpoint. The only timestamp-windowed queries are on `/cdrs`, `/sipflow`, the `/domains/{d}/statistics/*` family, `/accesslog`, and `/auditlog`. For changes-only sync, drive off `/auditlog` (§6.17) — not list-then-filter.

---

## 5. Error handling conventions

### 5.1 Status codes the old code branched on

- **2xx** — success. Empty body → `{}`.
- **404** — not found. Used as a control-flow signal in some flows (e.g., "try update; on 404, create").
- **409** — conflict. Treated as "already exists" and converted to an update path.
- **5xx** — surface body (truncated to ~500 chars) and treat as transient.

### 5.2 Error message shape is unreliable

The body may be JSON, may be plain text, may be HTML. The old code used regex matching on the message to classify:
- `/\b404\b|not found/i` → not-found
- `/\b409\b|already exists|duplicate/i` → already-exists

A rewrite should look at status code first and fall back to message regex only when needed.

### 5.3 No automatic retries

The old code did not implement automatic retry/backoff. Each operation either completes, throws, or is retried by the surrounding job runner (see §10). A rewrite should change this — see §5.4.

### 5.4 Rate limits — none documented; design defensively

The platform does not publish a rate-limit contract:

- Zero `429` responses defined in the v45 OpenAPI (~900 operations).
- Zero rate-limit headers (`X-RateLimit-*`, `Retry-After`) defined on any response.
- No `/limits`, `/quota`, or `/throttle` endpoint.
- `ApiKey` schema has IP / scope / read-only restrictions but no per-second/minute/hour quotas.
- iNSight's `api_v2_apikey_requests` counts requests for monitoring — counting ≠ throttling.

When clients push too hard, the cluster sheds load through degradation rather than 429:

- 5xx from the app layer when DB / core saturate
- 502 / 503 / 504 from the reverse proxy (may carry `Retry-After` opportunistically — operator-dependent)
- TCP connection drops or refusals
- **Increasing latency without errors** — the worst silent failure mode
- Operator-side WAFs may emit proper 429 + headers, but it's per-operator, not upstream-promised

**Why self-throttling is mandatory anyway.** The platform's permissiveness is not
permission. Destination NetSapiens clusters host other tenants whose live voice
traffic must stay healthy while we migrate. Our job is to protect that shared
infrastructure, not to extract maximum throughput from it. Self-throttling is the
mechanism; the discipline behind it is that we are guests on someone else's
production system.

**Recommended defaults** (starting envelope, not platform commitments — adjust empirically per cluster):

- Concurrency cap: 4–8 in-flight per domain
- Reads: ~5 RPS, writes: ~3 RPS within the 5 RPS overall ceiling; multipart uploads: 1–2 in-flight
- **Overall ceiling per destination host: 5 RPS** (conservative default; configurable)
- Bulk reads (CDRs, statistics): serialize with deliberate inter-page pauses
- Backup / restore operations: serialize globally; never parallelize

**Implementation: per-host token bucket, Redis-backed.**

- One bucket per destination host, keyed `ratelimit:ns:{host}` where `{host}` is
  derived from `platform_credentials.base_url`
- Refill rate = configured `rate_limit_rps` (default 5)
- Burst capacity defaults to `2 × rate_limit_rps` (configurable; tuned in
  Phase 2 against observed write patterns)
- Token acquisition via atomic Lua script to avoid races across Celery workers
- On bucket-empty: caller waits with jittered backoff rather than failing immediately

**Configuration storage vs. enforcement granularity — read carefully.**
Rate limit configuration is stored per credential row, per tenant
(`platform_credentials.rate_limit_rps` and `platform_credentials.rate_limit_burst`,
added in Phase 1.4 — see `DATA_MODEL.md` § 2.4 and `PROJECT_ROADMAP.md` Phase 1.4
substeps). **Enforcement, however, keys on the host derived from `base_url`, not on
the tenant.** Two tenants migrating to the same destination NetSapiens cluster
share one bucket — the destination platform is the shared resource being
protected, and per-tenant buckets would defeat that protection.

When tenant configurations for the same host disagree, the effective rate is
the **minimum** across all configs pointing at that host. The shared resource
doesn't care which tenant is more permissive; it cares about aggregate rate,
and minimum-wins guarantees we stay below any one tenant's stated ceiling.
On engine startup, the rate limiter logs a structured warning when conflicting
configurations are detected for the same host, so operators can see the
divergence and reconcile it if desired:

> `rate_limit.host_config_conflict host=ns-east.example.com tenant_configs=[(tenant_a, 5), (tenant_b, 8)] effective_rps=5`

**Backoff**: exponential with full jitter. Retry on 408, 429 (if it ever appears), 5xx, network errors. Do NOT retry on 400, 401, 403, 404, 409 (fix the request, not the rate). Honor `Retry-After` when present, fall back to exponential-with-jitter when not. Cap at 5–6 attempts.

**Alert on latency drift, not just status codes** — the cluster will get 5× slower
long before it errors. Track per-endpoint p50/p95. Sustained latency drift triggers
automatic rate halving; persistent degradation escalates to an operator-reviewed
pause. Specific numerical thresholds (drift ratio, observation window, halving
duration, escalation count) are calibrated during Phase 2 against observed
destination latency profiles — we have no operational data yet, and committing
specific numbers here would be false precision that becomes an unwarranted anchor
for implementers.

**Heavy operations to single-flight** regardless of overall concurrency. Each entry
consumes the bucket on its respective side (source-side reads consume the source
host bucket; destination-side writes consume the destination host bucket):

- *Read / source-facing:* `/cdrs` queries, recording fetches
- *Write / destination-facing:* TTS uploads, multipart media uploads, `/backup`,
  `/restore`, `POST /domains` (fans out into many internal writes)

Build a kill switch / circuit breaker — if error rate or p95 latency exceeds a threshold, pause the sync and alert. Don't expect the platform to push back; push back on yourself.

**Source-side throttling.** The same protective principle applies to source
platform reads. The default ceiling, token bucket mechanism, configuration
storage, and enforcement granularity are identical: 5 RPS per source host,
configurable via the source credential row, enforced per-host across all
tenants reading from that host. Reads are typically lower-impact than writes,
but the source platform also hosts live tenants whose voice traffic must not
be destabilized by a migration read pass.

**Inbound rate limiting** on this tool's own HTTP endpoints (protecting us
from our own clients, not the NetSapiens platforms from us) is a separate
concern handled by `slowapi` middleware at the FastAPI layer; see
`ARCHITECTURE.md` § 11 for that design.

---

## 6. Endpoints (grouped by entity)

Path-parameter conventions: `{domain}` is the tenant domain name, `{user}` is the username (subscriber), `{mac}` is the device MAC address.

### 6.1 Domains

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains` | List domains visible to credential |
| GET | `/domains/{domain}` | Fetch a single domain |
| GET | `/domains/{domain}/count` | **Existence check** (200 = exists, 404 = does not) |
| POST | `/domains` | Create domain |
| PUT | `/domains/{domain}` | Update |
| DELETE | `/domains/{domain}` | Delete |

Read-side fields seen: `domain` (canonical name), `display_name` / `displayName`, `reseller`. Naming flips between snake_case and camelCase across versions; normalize on read. The Domain entity has **no `last-modified-datetime` field** in v45 — for change detection use `/auditlog` (§6.17).

**`POST /domains` returns 409 on duplicate** with the standard `{ code, message }` `ErrorResponse` body. v2 explicitly validates and rejects duplicates (per the v1→v2 migration notes); no silent merge or overwrite. Both the inverse pattern (POST → 409 → PUT) and the read-first pattern (GET `/count` → POST or PUT) are valid for domains; read-first is preferred because it surfaces "exists and differs from intent" as a third case rather than blindly overwriting. The `/count` endpoint is deliberately cheap — its operation summary is literally "Check if Domain Exists".

### 6.2 Users / Subscribers

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/users` | List users in a domain |
| GET | `/domains/{domain}/users/{user}` | Fetch a single user |
| POST | `/domains/{domain}/users` | Create user |
| PUT | `/domains/{domain}/users/{user}` | Update user |

Read-side field names (try in this order; first non-empty wins):
- identifier: `user`, `username`, `login`, `subscriber`
- email: `email`, `portal_email`
- display name: `display_name`, `displayName`
- first/last: `first_name`/`firstName`, `last_name`/`lastName`
- timezone: `time_zone`, `timeZone`
- SIP login: `login_username`, `loginUsername` (often differs from `user`)
- scope/role: `service_code`
- voicemail PIN: `voicemail_login_pin` (string-of-digits, e.g. `"2468"`)
- `department`, `language_token`

Write payload (note the hyphenated keys — that's the write convention):

```jsonc
{
  "synchronous": "yes",
  "user": "first.last",
  "name-first-name": "First",
  "name-last-name": "Last",
  "login-username": "first.last@example.com.myvoip",
  "email-address": "first.last@example.com",
  "user-scope": "Basic User",
  "voicemail-login-pin": "2468",
  // optional: "service-code", "time-zone", "language-token", "department"
}
```

### 6.3 Sites

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/sites` | List sites |
| POST | `/domains/{domain}/sites` | Create site |

Read fields: `site` / `name`, `login_username`, `caller_id_number`, `caller_id_name`, `time_zone`, `display_name`.

Write requires `service-code: "system-site"` if not provided in source.

### 6.4 Devices / Phones

Two distinct concepts that are easy to confuse:

- **Phone inventory** — a MAC record at the domain level. `/domains/{domain}/phones` and `/phones/{mac}`.
- **User-device binding** — attaches a MAC from inventory to a specific user. `/domains/{domain}/users/{user}/devices`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/phones` | List MACs in domain inventory |
| GET | `/phones/{mac}` | Fetch a single MAC record |
| POST | `/domains/{domain}/phones` | Provision a new MAC into inventory |
| PUT | `/phones/{mac}` | Update a MAC record |
| GET | `/domains/{domain}/users/{user}/devices` | List a user's bound devices |
| POST | `/domains/{domain}/users/{user}/devices` | Bind a MAC to a user |
| PUT | `/domains/{domain}/users/{user}/devices/{device}` | Update a binding |
| DELETE | `/domains/{domain}/users/{user}/devices/{device}` | Detach a device |

Read fields on phone inventory: `mac_address` / `device-provisioning-mac-address` / `macaddr`, plus a sprawling family of `device-provisioning-*` (SIP URI, registration username, transport, codec, encryption, SBC/core server) and `device-models-*` (brand, model). The exact field set varies by phone type.

Write payload, user-device binding (intentionally minimal — see Gotcha #3):

```jsonc
{
  "synchronous": "yes",
  "device": "first.last",
  "device-provisioning-mac-address": "001122334455"
}
```

### 6.5 Phone numbers / DIDs

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/phonenumbers` | List numbers in a domain |
| GET | `/phonenumbers` | List numbers across all visible domains |
| GET | `/domains/{domain}/phonenumbers/{phoneNumber}` | Fetch one |
| POST | `/domains/{domain}/phonenumbers` | Create |

Read fields: `phone_number` / `phonenumber` / `number` / `did`, `user`, `display_name`, `type` / `number_type` / `service_type`, plus a family of `dial_rule_*` / `dial-rule-*` fields for translation/forwarding.

Numbers occasionally arrive as JSON numbers rather than strings — coerce to string on read.

**A Phonenumber record IS a DialRule.** The phonenumber endpoints are a focused projection over a subset of the full `DialRule` schema, scoped to inbound DID routing — the `dial-rule-*` fields exposed here are the same physical fields the dialrule endpoint exposes. What this projection does NOT expose: matching dimensions other than the DID itself (`from-uri`, day-of-week, date range, time range), the source rewrite triple (`source-scheme`, `source-user`, `source-host`), `destination-scheme`, and the `dialrule` ID. For full-fidelity migration (after-hours/holiday variants, source-based routing, source URI rewrites, multiple rules per DID), enumerate `/domains/{d}/dialplans/{p}/dialrules` directly — see §6.16. The phonenumber endpoints remain idiomatic for the simple "DID → destination" case.

### 6.6 Emergency addresses (user-scoped)

**Validation is mandatory, not optional.** Before any address is created on
or attached to a user, it must be validated against
`POST /ns-api/v2/domains/{domain}/addresses/validate`. The validate response
returns a PIDF-LO normalized form (`address-formatted-pidflo`) plus
`ValidationStatus` and `Adjusted` flags. The create/update call that follows
must use the normalized payload from the validate response — **never** the
raw user-entered address. The prior codebase did not implement this step;
this is a deliberate change in this rewrite.

**Why this matters.** Emergency addresses drive E911 routing. When a phone
dials 911, the address attached to the user is what the PSAP receives.
A wrong or unnormalized address sends responders to the wrong location, and
the operator hosting the phone bears legal liability for the routing failure.
Validation is the platform's mechanism for guaranteeing the address resolves
to a real, dispatchable location before the user can dial 911 against it.
Skipping the validate step to save an API call is not a tradeoff we're
authorized to make on behalf of the operators who deploy this tool.

**Flow:**

1. Migration engine reads source-side address fields per the alias table below.
2. Engine calls `POST /domains/{destination_domain}/addresses/validate` with the
   address fields assembled into the validate request shape.
3. Engine inspects `ValidationStatus` on the response:
   - `"VALID"` — proceed. Use the `address-formatted-pidflo` block from the
     response as the source of truth for the subsequent create call.
   - anything else — handling is a **Phase 2 decision based on operator
     preference** (block the user create entirely, vs. continue with the
     unvalidated address and flag prominently in the dry-run report). Do not
     guess this behavior now; surface it as a configuration question when
     Phase 2 begins.
4. Engine inspects `Adjusted` on the response:
   - `"true"` — NetSapiens corrected something in the address (street
     normalization, ZIP+4 expansion, casing, etc.). The engine uses the
     normalized payload regardless; `Adjusted` is informational, not an error.
     Surface every `Adjusted: true` case in the dry-run report so the operator
     reviewing the migration can spot-check that the corrections are
     acceptable before commit.
5. Engine calls `POST /domains/{destination_domain}/users/{user}/addresses`
   with the normalized payload from step 3. Validation does **not** happen at
   the create step — it has already happened at step 2, and the create call
   trusts the validated payload.

**Sample validate response (PIDF-LO block):**

```json
"address-formatted-pidflo": {
  "HouseNumber": 8910,
  "StreetName": "UNIVERSITY CENTER",
  "StreetSuffix": "LN",
  "City": "SAN DIEGO",
  "StateCode": "CA",
  "Zip": 92122,
  "PlusFour": 1012,
  "County": [],
  "Country": "US",
  "AddressType": "E911",
  "LocationId": "a-6525c1ae9d7ff",
  "ValidationStatus": "VALID",
  "Adjusted": "true"
},
"address-provisioned-carrier-name": "bandwidth"
```

Note: per Gotcha #12, `Adjusted` arrives as a string `"true"` in this example —
handle as a multi-form boolean.

**Validate request shape.** The request shape mirrors the existing create payload
described at the bottom of this section — hyphenated keys (`address-line-1`,
`address-line-2`, `address-city`, `address-state-province-abbreviation`,
`address-postal-code`, `address-country-abbreviation`). **Phase 2 verification
item:** confirm against a live cluster whether the validate endpoint accepts
identical keys to the create endpoint or has its own shape. Until verified,
default to the hyphenated-keys shape that the create endpoint is known to accept.

**`LocationId` semantics — verification item.** The validate response includes
a `LocationId` that appears to be a stable handle for the validated address
within NetSapiens' addressing subsystem. Whether `LocationId` must be passed
back as a binding key in the subsequent create call, or whether the full
`address-formatted-pidflo` block is sufficient, is not unambiguous from the
prior codebase or the developer review. **Phase 2 verification item:** test
both shapes against a live cluster and pin down which the platform requires.
Until verified, default to sending the entire PIDF-LO block on the create
call; that is the more inclusive shape and should not be rejected even if
`LocationId` alone would also work.

**Relationship to other sections:**

- *Gotcha #6* notes that User Address and the Address Endpoint are different
  entities. That gotcha is still correct and unchanged. The validate-then-create
  flow described here applies to the **User Address** side — § 6.6. Validation
  is a prerequisite for that side; the Address Endpoint side has its own
  semantics covered separately.
- *§ 6.7 (Address endpoints — E911 routing targets)* references addresses
  created on users. Validation happens at the § 6.6 step (creating the user
  address), **not** at the § 6.7 step. § 6.7's endpoint consumes an already-
  validated address; the engine must not re-validate at the § 6.7 stage.

**Endpoints:**

| Method | Path | Purpose |
|---|---|---|
| POST | `/domains/{domain}/addresses/validate` | **Required first step.** Validate raw address, receive PIDF-LO normalized form |
| GET | `/domains/{domain}/addresses?show_all_personal=yes` | Preferred: list all personal addresses in domain |
| GET | `/domains/{domain}/users/{user}/addresses` | Fallback: list one user's |
| POST | `/domains/{domain}/users/{user}/addresses` | Create (must use validated PIDF-LO payload) |

Read field aliases (tried in order):
- id: `id`, `address_id`, `address-id`, `emergency_address_id`, `emergency-address-id`
- street1: `street`, `street1`, `address1`
- street2: `street2`, `address2`
- postal: `postal_code`, `postalCode`, `zip`, `zipcode`
- state: `state`, `province`
- name: `display_name`, `displayName`, `description`
- status: `status`, `validation_status`
- formatted: `formatted_address`, `formatted-address`

Write payload uses hyphenated keys: `address-line-1`, `address-line-2`, `address-city`, `address-state-province-abbreviation`, `address-postal-code`, `address-country-abbreviation`.

### 6.7 Address endpoints (E911 routing targets)

Distinct entity from §6.6 — these are domain-level routing targets that user emergency addresses can reference.

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/addresses/endpoints` | List E911 endpoints |
| POST | `/domains/{domain}/addresses/endpoints` | Create |

Key fields: `emergency_address_id` / `emergency-address-id` (links back to a §6.6 address), `address_callback_number`, `caller_name`, `carrier`, `address_formatted_pretty` / `address-formatted-pidflo`, the same address line/city/state/postal fields as §6.6, plus `ip_address_public` and `count_users_configured` / `sub_count_total`.

Write payload references the linked address by `emergency-address-id`.

### 6.8 Contacts / address book

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/users/{user}/contacts` | List user's personal contacts |
| POST | `/domains/{domain}/users/{user}/contacts` | Create personal contact |
| GET | `/domains/{domain}/contacts` | List shared (domain) contacts |
| POST | `/domains/{domain}/contacts` | Create shared contact |

Read field aliases are the worst of any entity — try these in order:
- id: `id`, `contact_id`, `contact-id`
- first: `name_first_name`, `first_name`, `firstName`, `first`
- last: `name_last_name`, `last_name`, `lastName`, `last`
- email: `email`, `email_address`, `emailAddress`
- phone: `phone_number`, `phonenumber`, `telephone`, `tel`, `mobile`, `phonenumber_cell`, `phonenumber_home`, `phonenumber_work`
- name: `display_name`, `name`, `full_name`, `fullName`
- company: `company`, `organization`

Write keys are hyphenated: `name-first-name`, `name-last-name`, `phonenumber-work`, `email`, `company`.

### 6.9 Blocked numbers

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/blocked_numbers` | List |
| POST | `/domains/{domain}/blocked_numbers` | Add |

Body shape is unusual — a nested object:

```jsonc
{
  "phone-numbers-to-reject": {
    "enabled": "yes",
    "remove": "no",
    "parameters": ["+15551234567"]
  }
}
```

Numbers must be E.164. See Gotcha #7 for the normalization rule the old code applied.

### 6.10 Connections (SIP trunks)

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/connections` | List |
| GET | `/domains/{domain}/connections/{id}` | Fetch one |
| POST | `/connections` | Create (note: not domain-scoped — global path) |
| PUT | `/domains/{domain}/connections/{id}` | Update |

Read fields: `connection_orig_match_pattern` (outbound match), `connection_term_match_pattern` (inbound match), `connection_address`, `description`, the `connection_sip_registration_*` family (username, password, realm), `connection_sip_transport_protocol` (UDP/TCP/TLS), and the `connection_orig_enabled` / `connection_term_enabled` flags.

Create payload must include a `domain` field in the body even though the endpoint isn't domain-scoped:

```jsonc
{
  "synchronous": "yes",
  "domain": "example.com.myvoip",
  "connection-orig-match-pattern": "...",
  // optional registration + transport fields
}
```

### 6.11 Auto attendants

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/autoattendants` | List domain-level AAs |
| GET | `/domains/{domain}/users/{user}/autoattendants/{prompt}` | Fetch user-level AA |
| POST | `/domains/{domain}/autoattendants` | Create domain AA |
| PUT | `/domains/{domain}/users/{user}/autoattendants/{prompt}` | Update user AA |
| DELETE | `/domains/{domain}/users/{user}/autoattendants/{prompt}` | Delete |

Fields: `attendant_name`, `starting_prompt` / `starting-prompt`, `read_path`, `time_frame`.

**Identity model**: AAs are keyed by `starting-prompt` — a string identifier unique within `(user, dial-plan)`. List responses include `read-path` so you can construct the GET URL for a specific attendant. Sub-tier prompts cascade through the nested `AutoAttendantTier` structure, which references prompts and option targets by ID/path — never opaque GUIDs. Media model is described in §9.

### 6.12 Call queues

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/callqueues` | List |
| GET | `/domains/{domain}/callqueues/{queue}` | Fetch one |
| POST | `/domains/{domain}/callqueues` | Create |
| PUT | `/domains/{domain}/callqueues/{queue}` | Update |

Fields: `callqueue` (identifier), `description`, `callqueue-dispatch-type`, `callqueue-agent-dispatch-timeout-seconds`, `callqueue-max-wait-timeout-minutes`, `callqueue_count_agents_total`. Numeric fields often arrive as strings — see Gotcha #11.

`CallQueue.callqueue-dispatch-type` enum has a label-vs-internal-name mismatch (documented in `x-apidog-enum`):

| Label | Internal name | Behavior |
|---|---|---|
| `Round-robin` | `1stAvail` | First-available, NOT rotation (the misleading one) |
| `Tiered Round-robin` | `RoundRobin` | Actual rotation |
| `Ring All` | `SRing` | Everyone rings |
| `Linear Cascade` | `SRingOrdered` | Cascade with per-agent ordering |
| `Linear Hunt` | `Linear` | Sequential by per-agent ordinal |
| `Call Park` | — | Parking lot |

The queue itself has **no `last-modified-datetime`**; for change detection use `/auditlog` (§6.17). MOH for queues is inherited from the domain-level slot set (§9) — there is no per-queue MOH-file pointer in the v45 schema.

#### 6.12.1 Agent membership (sub-resource)

Agents are an independent sub-resource — not a property on the queue, not a field on the user. `CallQueue.callqueue_count_agents_total` is a derived counter only.

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/callqueues/{queue}/agents` | List members |
| GET | `/domains/{domain}/callqueues/{queue}/agents/count` | Count |
| GET | `/domains/{domain}/callqueues/{queue}/agents/{id}` | Fetch one |
| POST | `/domains/{domain}/callqueues/{queue}/agents` | Add |
| PUT | `/domains/{domain}/callqueues/{queue}/agents/{id}` | Update config |
| DELETE | `/domains/{domain}/callqueues/{queue}/agents/{id}` | Remove |
| GET | `/domains/{domain}/agents` | All memberships in the domain (cross-queue) |
| GET | `/domains/{domain}/statistics/agent[/...]` | Per-agent metrics |
| GET | `/domains/{domain}/statistics/agentLog` | Agent activity log |
| PATCH | `/domains/{domain}/callqueues/{queue}/agents/{id}/login` | Log in |
| PATCH | `/domains/{domain}/callqueues/{queue}/agents/{id}/logout` | Log out |
| PATCH | `/domains/{domain}/callqueues/{queue}/agents/{id}/onecall` | One-call mode |
| PATCH | `/domains/{domain}/callqueues/all/agents/{id}/{status}` | Set custom status across every queue the agent is in |

`{callqueue-agent-id}` is one of:
- `user@domain` — user-tied; all of the user's registered devices ring as one entity
- `sip:device@domain` — device-tied; only that specific device participates
- offnet — external numbers (read-only `entry-type`)

The composite key is `(callqueue, callqueue-agent-id)` — the same user can appear as both `user@domain` and as multiple `sip:device@domain` rows in the same queue. With user-auth, `~` substitutes for `user@domain`.

`PATCH /callqueues/all/agents/{id}/{status}` is for status changes only; **`all` cannot be used for membership operations or PUT**. `{status}` accepts free-form path segments for custom statuses; the platform tracks up to eight (`cust1`–`cust8`) plus named ones (`break`, `lunch`, `meeting`) in the `Agentlog` `*_sec` counters.

**Per-agent fields** (writeable config — same user can carry different values in different queues):
- `callqueue-agent-availability-type` ∈ {`automatic`, `manual`, `disabled`, `offnet-automatic`}
- `callqueue-agent-wrap-up-allowance-seconds`
- `callqueue-agent-dispatch-order-ordinal` — order WITHIN this queue (Linear/Cascade)
- `callqueue-agent-dispatch-queue-priority-ordinal` — order ACROSS this agent's queues (when free, which queue claims them)
- `limits-max-active-calls-total` (default and recommended: 1)
- `auto-answer-enabled`
- `callqueue-agent-answer-confirmation-enabled` — protects against ghost rings on mobile
- `callqueue-agent-max-concurrent-sms-conversations`

**Read-only state/projection fields:**
- `callqueue-agent-has-registered-devices` ∈ {`yes`, `no`, `push-enabled`, `offnet`} — `no` overrides everything; an agent with no registered device gets zero calls regardless of login state
- `callqueue-agent-availability-for-dispatch` — system-computed dispatch readiness
- `callqueue-agent-entry-type` ∈ {`device`, `user`, `offnet`}
- `active-calls-total-current`
- `last-modified-datetime` (config AND status changes — high-noise; useless for config-only delta)
- `last-callqueue-dispatch-datetime` (drives longest-idle math)
- Convenience projections from the linked User: `login-username`, `name-full-name`, `agent-name-first-name/last-name`, `agent-department`, `agent-site`, `agent-user-scope`, `agent-status-message`

**Three orthogonal state axes** — naive sync code conflates them:

1. **Membership** — does `(queue, agent-id)` row exist? POST / DELETE on `/agents`.
2. **Configuration** — wrap-up, ordinals, limits. PUT on `/agents/{id}`.
3. **Runtime state** — login / logout / wrap-up / on-call / custom status. PATCH action endpoints.

The schema explicitly recommends action endpoints (PATCH) for state changes rather than flipping `callqueue-agent-availability-type` via PUT — the actions emit proper events that `Agentlog` then captures; bare PUT may not. For sync/restore, capture all three layers; restoring membership only leaves agents in the default `automatic` state, which is likely wrong.

**Auto-logout drift**: `CallQueue.callqueue-agent-auto-logout-after-missed: yes` flips an agent to `manual` after a missed call. Sync state changes without your code doing anything; store membership snapshots with timestamps and accept that runtime state has its own clock.

### 6.13 Answer rules (call routing rules)

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/users/{user}/answerrules` | List |
| GET | `/domains/{domain}/users/{user}/answerrules/{timeframe}` | Fetch one |
| POST | `/domains/{domain}/users/{user}/answerrules` | Create |
| PUT | `/domains/{domain}/users/{user}/answerrules/{timeframe}` | Update |
| PUT | `/domains/{domain}/users/{user}/answerrules/reorder` | Reorder (body is array of rules) |
| DELETE | `/domains/{domain}/users/{user}/answerrules/{timeframe}` | Delete |

Each rule is keyed by its `time-frame` — there is no separate `name` field. Top-level fields beyond the feature blocks: `domain`, `user`, `time-frame`, `enabled` (yes/no master toggle, required), `is-active` (read-only, computed against the active timeframe stack), `order` (read-only int; lower = higher priority), `new-position` (write-only, enum `"top"|"bottom"` — the only way to change priority via the API; you cannot directly write `order`), `time_range_data` (read-only expanded schedule).

**Twelve nested feature blocks** (the old code knew five):

| Key | Schema kind | Body |
|---|---|---|
| `simultaneous-ring` | `AnswerruleFeatureSimRing` | Per-leg parameter strings (semicolon-delimited tokens) |
| `do-not-disturb` | inline | `{ "enabled": "yes" \| "no" }` only — no `parameters` |
| `forward-always` | `AnswerruleFeature` | `{ enabled, parameters }` |
| `forward-on-active` | `AnswerruleFeature` | Fires when user is on a call |
| `forward-on-busy` | `AnswerruleFeature` | |
| `forward-no-answer` | `AnswerruleFeature` | Timeout lives on User, NOT on the rule (see below) |
| `forward-when-unregistered` | `AnswerruleFeature` | |
| `forward-on-dnd` | `AnswerruleFeature` | Distinct from `do-not-disturb` itself; v2-era addition |
| `forward-on-spam-call` | `AnswerruleFeature` | Spam-detected calls |
| `call-screening` | inline | `{ "enabled": "yes" \| "no" }` only |
| `phone-numbers-to-allow` | `AnswerruleFeatureWithRemove` | Allowlist |
| `phone-numbers-to-reject` | `AnswerruleFeatureWithRemove` | Rejectlist |

`find-me/follow-me` is NOT a separate feature — model it as `simultaneous-ring` with delay parameters. `voicemail-skip` is NOT a separate feature — model it as `forward-always` to a `vmail_*` target.

**`parameters` shape: always `(string | number)[]`**, never a nested object. Strings are prefix-encoded:

```
user_5555            → forward to user 5555
queue_234            → forward to a call queue
vmail_5555           → forward to user 5555's voicemail
phone_5555           → forward to a specific phone/device
park_1234            → park slot
aa_AutoAttendantName → auto attendant by name
18005551234          → raw E.164 (number, not string)
1234                 → extension digits (number)
```

`AnswerruleFeatureSimRing` extends the syntax with semicolon-delimited tokens — per-leg ring control is encoded into the string, not separate fields:

```
"1234wp"                         → ring 1234 with prompt (confirmation)
"3456;delay=15"                  → ring 3456 after a 15s delay
"confirm_18005551234;delay=20"   → external number, prompt to confirm, 20s delay
"<OwnDevices>"                   → all of this user's registered devices
```

Sim-ring entries need a micro-parser: split on `;`, unpack `delay=N`, unpack the head prefix.

`AnswerruleFeatureWithRemove`: same `(string|number)[]` body, with implicit "remove" semantics on PUT — sending an empty `parameters` list clears entries rather than no-op'ing.

`do-not-disturb` and `call-screening` carry **only** an `enabled` flag — sending `parameters` will be rejected or silently dropped.

**`PUT .../answerrules/reorder` takes an array body, not an object** (Gotcha #28).

#### 6.13.1 Critical: rule config is split between Rule and User

Several "answer rule features" actually have their parameters on the **User** object, not on the rule. Sync code that treats a rule as self-contained will silently break restoration:

| Behavior | Where it lives |
|---|---|
| No-answer timeout (how long before `forward-no-answer` fires) | `User.ring-no-answer-timeout-seconds` |
| Allow-list master toggle | `User.phone-numbers-to-allow-enabled` (the rule holds the numbers) |
| Reject-list master toggle | `User.phone-numbers-to-reject-enabled` |
| Screening master toggle | `User.call-screening-enabled` (the rule's `call-screening.enabled` further gates per-timeframe) |
| Anonymous-call rejection | `User.reject-anonymous-calls-enabled` (no rule-level equivalent) |

You cannot have a 25-second no-answer timeout in business hours and 45 seconds after-hours — the timeout is a User property, applied uniformly across all rules. Rule-level `call-screening.enabled=yes` only screens if the User also has `call-screening-enabled=yes`. Capture both halves.

#### 6.13.2 Legacy v1 field-name mapping

If you encounter v1-shaped data (older exports, mixed-platform installs), the `AnswerruleLegacy` schema gives the translation. Pattern: `<3-letter-code>_control` is the enabled flag; `<3-letter-code>_parameters` is the array.

```
acp_*  → phone-numbers-to-allow
dnd_*  → do-not-disturb (control only)
fbu_*  → forward-on-busy
fna_*  → forward-no-answer
fnr_*  → forward-when-unregistered
foa_*  → forward-on-active
for_*  → forward-always
fsp_*  → forward-on-spam-call
pna_*  → phone-numbers-to-allow (alternate)
rej_*  → phone-numbers-to-reject
scr_*  → call-screening (control only)
sim_*  → simultaneous-ring
priority → order ;  enable → enabled ;  active → is-active
```

`forward-on-dnd` has NO legacy mnemonic — it's a v2-era addition; gate on `GET /version` for pre-v44 installs.

### 6.14 Timeframes (schedules)

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/timeframes` | List shared |
| GET | `/domains/{domain}/users/{user}/timeframes` | List user-scoped |
| POST | `/domains/{domain}/timeframes` | Create shared |
| POST | `/domains/{domain}/users/{user}/timeframes` | Create user-scoped |

Fields: `timeframe_name` / `timeframe-name`, `timeframe_type` (`always`, `specific_dates`, `days_of_week`, `holiday`), and one of:
- `timeframe_specific_dates_array`
- `timeframe_holiday_array`
- `timeframe_days_of_week_array`

Domain-shared timeframes carry `user: "*"` in the create payload; user-scoped use the actual username.

### 6.15 Misc

- `GET /version` — health check / version probe. Field set varies by deployment.

#### 6.15.1 Backup and restore (v45)

The old code's `PUT /domains/{domain}/restore` path is wrong for v45 — restore is global with the domain identified in the body. The entire surface:

| Method | Path | Purpose |
|---|---|---|
| POST | `/backup` | Full system backup (super-user only) |
| POST | `/domains/{domain}/backup` | Single-domain manual backup |
| GET | `/restore` | Read available restore points; issues confirmation token |
| PUT | `/restore` | Execute restore using that token |

**Backup is synchronous from the caller's perspective**, returning `BackupResponse`:

```jsonc
{
  "backup-hostname": "core1.example.com",
  "backup-index": 12345,
  "domain": "example.com",
  "type": "manual",
  "backup-log-link": "https://...",
  "data-sync-results": {
    "complete-file-backup-time-ms": 8412,
    "uploaded": 47, "upload-size": 12582912, "deleted": 3
  },
  "database-backup-results": {
    "status": "success",
    "duration-main-loop-ms": 2150,
    "manual-index": 12345,
    "complete-database-backup-time-ms": 4302
  }
}
```

Three things to know:

1. **Synchronous, no 202 path.** No job ID, no polling. Large backups can take minutes; HTTP client must tolerate long timeouts.
2. **Data lives server-side** — the response is a *handle* `(backup-hostname, backup-index, type)`; storage is API-managed (the `index` description references "the defaulted file name on AWS"). **No download API**, no air-gapped export, no cross-cluster migration via backup.
3. **Includes both config and media** — `database-backup-results` covers the relational store; `data-sync-results` covers the file storage (greetings, voicemails, MOH, recordings). No flag to take config-only.

**Restore is two-step with a confirmation token.** Step 1 — `GET /restore` (with a JSON request body — yes, GET-with-body):

```jsonc
{
  "hostname": "core1.example.com",
  "domain": "example.com",
  "type": "manual",
  "index": "12345",
  "geo": "no",
  "show-file-details": "yes"
}
```

This reads the inventory of the specified backup point and returns a `confirmation-value` token. Step 2 — `PUT /restore` with the same body plus `confirmation-value`. The token must match what step 1 issued; skip step 1 or send a stale token and the PUT rejects.

- `type` ∈ {`manual`, `nightly`}. You can restore from nightlies even if no manual snapshot was taken; nightlies are usable as DR for free.
- `geo: "yes"` replicates the restore to all geo-distributed cluster copies. Default `"no"` is local-only — multi-geo deployments must set `"yes"` or end up with inconsistent regional state.
- `show-file-details` affects response verbosity only.
- `index` is server-assigned monotonic; do NOT generate client-side.

**Restore is destructive whole-domain replacement.** No `merge` flag, no `conflict-strategy`, no `dry-run`, no entity-selection parameter. Anything created after the backup point is lost. The `confirmation-value` gate exists because of this. **Same-domain only** — no source/target split, no rename-to, no user mapping table. Cross-domain cloning is a script-level operation through entity CRUD, not backup/restore.

Footguns:
- `GET /restore` takes a JSON body, not query params — some HTTP clients refuse to send a body on GET.
- `backup-hostname` binds the backup to its origin cluster; no portable cross-cluster restore.
- `backup-log-link` from the matching `BackupResponse` is the per-file failure diagnostic on a restore.
- Permissions tier: `POST /backup` is super-user only; `POST /domains/{d}/backup` is Office Manager+ on the domain (Reseller for cross-domain).
- No backup deletion endpoint — retention is server-side configuration.

### 6.16 Dial plans, dial rules, number filters, and dial policies

Three orthogonal first-class resources that the old code partially conflated. None of them is what the others are.

#### 6.16.1 Dial plans (containers)

| Method | Path | Purpose |
|---|---|---|
| GET | `/dialplans` | List system-wide dial plans |
| GET | `/domains/{domain}/dialplans` | List per-domain plans |
| GET | `/domains/{domain}/dialplans/{dialplan}` | Fetch |
| POST/PUT/DELETE | (same path with `{dialplan}`) | Mutate |

`Dialplan` schema is thin: `dialplan_id`, `domain`, `dial-rule-dial-plan` (name), `dial-rule-description`. A domain typically has one auto-created plan with the domain's name plus chained inheritance to a system table. The interesting structure lives in the child dialrules.

#### 6.16.2 Dial rules (matching + translating directives)

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/dialplans/{dialplan}/dialrules` | List |
| GET | `/domains/{domain}/dialplans/{dialplan}/dialrules/{id}` | Fetch one |
| POST | `/domains/{domain}/dialplans/{dialplan}/dialrules` | Create |
| PUT | `/domains/{domain}/dialplans/{dialplan}/dialrules/{id}` | Update |
| DELETE | `/domains/{domain}/dialplans/{dialplan}/dialrules/{id}` | Delete |

Two halves: **matching** (seven dimensions) and **translation** (where to send + optional source rewrite).

```jsonc
{
  "domain":                     "example.com",         // required
  "dial-rule-dial-plan":        "example.com",         // required, parent plan
  "dialrule":                   "<deterministic id>",  // required, see below

  // Matching (7 fields)
  "dial-rule-matching-to-uri":      "1*",              // required
  "dial-rule-matching-from-uri":    "*",
  "dial-rule-matching-day-of-week": "*",               // '*' | '0'-'6' (Sun=0) | '[0-6]'
  "dial-rule-matching-start-date":  "*",
  "dial-rule-matching-end-date":    "*",
  "dial-rule-matching-start-time":  "*",
  "dial-rule-matching-end-time":    "*",
  "enabled":                        "yes",

  // Translation (action + destination + source rewrite)
  "dial-rule-application":          "to-user",         // 26-value enum, see below
  "dial-rule-parameter":            "",
  "dial-rule-translation-destination-scheme": "[*]",
  "dial-rule-translation-destination-user":   "1234",
  "dial-rule-translation-destination-host":   "example.com",
  "dial-rule-translation-source-scheme":      "[*]",
  "dial-rule-translation-source-user":        "",
  "dial-rule-translation-source-host":        "",
  "dial-rule-translation-source-name":        "",      // caller-id-name override

  "dial-rule-description":          ""
}
```

**Source-rewrite fields are the most-missed** — they let you rewrite caller identity, not just destination.

**Ordering is by specificity, not explicit priority.** There is no `order` or `priority` field on a dialrule. More-specific patterns win over less-specific; `*` is the lowest-precedence catch-all. Control routing precedence by writing more-specific patterns, not by reordering.

**`dialrule` ID is deterministic**, per the schema's own description:

> base64 of the concatenation, with `||` as separator, of these fields in order: `dial-rule-matching-to-uri`, `dial-rule-matching-from-uri`, `dial-rule-matching-day-of-week`, `dial-rule-matching-start-date`, `dial-rule-matching-end-date`, `dial-rule-matching-start-time`, `dial-rule-matching-end-time`

Implications: predict the ID before creating; the matching tuple IS the identity; changing any of the seven matching fields is a delete-then-create rather than an update; you can dedupe without a round-trip; retries are idempotent by construction. Worth coding the encoder once and using it everywhere.

**`dial-rule-application` enum** — 26 values:

```
Routing:
  to-user, to-user-residential
  to-callqueue
  to-callqueue-announce-count-callers-ahead
  to-callqueue-announce-expected-wait-time
  to-voicemail, to-voicemail-residential
  to-connection, to-connection-or-user-no-failover
  to-single-device

Anti-spam:
  spam-screening

Inventory state:
  available-number  (in inventory, unrouted)

Header manipulation (SIP customization):
  to-connection-add-header
  to-connection-add-header-no-timeout
  to-connection-add-header-force-caller-id
  to-connection-block-caller-id
  to-connection-no-timeout
  to-single-device-add-header
  to-single-device-add-header-allow-voicemail
  to-single-device-add-header-allow-voicemail-residential
  to-user-add-header
  to-user-residential-add-header
  to-user-notify-of-recording

Special:
  hangup
  to-user-answer-and-fake-ringback   (for AA flows)
  toggle-timeframe                   (flip an active timeframe — powerful for after-hours/holiday)
```

`toggle-timeframe` and `to-user-answer-and-fake-ringback` are the two most likely to surprise sync code that has only seen the simple cases.

**Relationship to phonenumbers**: a phonenumber record IS a dial rule (§6.5). The phonenumber endpoints are a focused projection over a subset of `DialRule` fields. Use `/phonenumbers` for the simple "DID → user/queue/voicemail" case (with caller-id-name override); use `/dialrules` for full fidelity (time-of-day variants, source-based routing, source URI rewrite, multiple rules per DID).

#### 6.16.3 Number filters (call-blocking deny list)

Distinct from answer-rule reject lists (§6.13) and from any concept of a dial rule. Backed by the `CallBlocking` schema.

| Method | Path | Purpose |
|---|---|---|
| GET / POST / DELETE | `/domains/{domain}/number-filters` | Domain-level deny list |
| GET / POST / DELETE | `/domains/{domain}/users/{user}/number-filters` | User-level |

Body:
- `domain`, `user` (required)
- `enabled` (yes/no), `is-active` (read-only)
- `phone-numbers-to-reject` (object holding the blocked list)

No match patterns, no time-of-day, no translation — pure deny list. Coexists with the answer-rule level `phone-numbers-to-reject` and the User-level master toggles (§6.13.1) — three layers, all real, capture all.

> Spec doc bug worth flagging: the user-scoped GET path is documented in v45 as `/domains/{domain}/users/{user}number-filters` (missing slash) while the POST/DELETE are `/users/{user}/number-filters`. Almost certainly a doc bug; the slashed form is canonical.

#### 6.16.4 Dial policies (outbound permissions)

| Method | Path | Purpose |
|---|---|---|
| GET / POST | `/dialpolicy` | Global dial policies |
| GET / POST / PUT / DELETE | `/dialpolicy/{policy}/permission` | Permissions |
| ... | `/domains/{domain}/dialpolicy[/...]/permission` | Domain-scoped |

Outbound dial permissions — international, premium, blocked country codes. Mentioned for completeness so it isn't conflated with dial rules or number filters.

### 6.17 Audit log (the change feed for incremental sync)

Since v45 has no server-side `modified-since` filter on any config-entity list endpoint (§4.2), and per-entity update timestamps are sparse and inconsistent, the architecturally correct approach to changes-only sync is to drive incremental updates from the audit log.

The audit log is the **conceptual source of truth** for "what changed on the
platform." This section describes the audit log itself — what it contains,
what its records mean, how to interpret them, and the sync pattern that
consumes them. The **delivery mechanism** for getting those audit events into
this tool — historically polling, now webhook-driven — is covered separately
in § 8 (Webhooks / events). This section is intentionally delivery-agnostic;
read § 8 for the wire protocol.

| Method | Path | Purpose |
|---|---|---|
| GET | `/auditlog` | List audit events with `datetime-start` / `datetime-end` window, plus optional `target-domain`, `target-object`, `action-type` filters. Still useful for backfill, gap recovery, and ad-hoc queries even when ongoing sync is webhook-driven. |

Each `Auditlog` row carries:

```
timestamp-datetime
by-ip / by-user / by-client / by-domain
action-type           ← create/update/delete classifier (enum NOT documented in OpenAPI)
target-host
target-domain
target-user
target-object         ← entity type ("user", "callqueue", "dialrule", ...)
auditlog-details      ← freeform object with the change specifics (typed `object`)
```

**Sync pattern (delivery-agnostic):**

```
1. Receive a change event (via webhook push or audit-log poll — see § 8)
2. Normalize the event into a (target-domain, target-object, target-user)
   identity tuple. Webhook payload shape is verified against the `Auditlog`
   schema described above (Phase 2 verification item — see § 8);
   poll-delivered events match this schema directly per the OpenAPI.
3. Dedupe within the current sync batch — multiple events affecting the same
   entity within a short window collapse to one fetch
4. Fetch each unique entity from its CRUD endpoint to get current state
5. Reconcile against local state
6. Advance the per-source-of-events checkpoint (last-event-id for webhook
   delivery, last-timestamp for poll delivery — § 8 specifies which)
```

Cost: O(changes), not O(entities). For a 500-user domain with ~50 daily changes, this is two orders of magnitude cheaper than nightly full enumeration. This cost profile holds regardless of delivery mechanism — what changes between polling and webhooks is *latency* and *operational overhead*, not throughput.

**Caveats** (conceptual; delivery-specific mitigations are in § 8):

- The `action-type` enum is NOT documented in the OpenAPI; `auditlog-details`
  is untyped (`object`). Discover the vocabulary empirically against your
  operator's cluster — log a sample period and reverse-engineer the strings
  you care about. Common pattern (unverified) is `<entity>.<verb>` (e.g.,
  `user.update`, `callqueue.create`).

- **Audit-log retention is operator-configured.** Regardless of how events
  are delivered, the underlying audit log has a finite retention window
  determined by the operator. If this tool falls behind (paused job,
  webhook receiver outage, missed events) by longer than that retention,
  the gap cannot be reconstructed from `/auditlog` — events older than
  retention are simply gone. Periodic full-scan reconcile per domain
  (weekly is a reasonable default) is the only way to catch:
  - Events lost to retention rollover
  - Deletions performed through admin tools that bypass the audit trail
  - Replication anomalies between audit log and entity state
  - Discrepancies introduced by webhook delivery failures that exceeded
    retry budgets

  Full-scan reconcile is mandatory infrastructure for any incremental sync
  strategy against this platform; it is not optional belt-and-suspenders.

#### 6.17.1 Per-entity timestamp inventory (for reference)

When you can't or shouldn't use the audit log, the entity-level timestamps look like this:

| Entity | Has `last-modified-datetime`? | Notes |
|---|---|---|
| User | Yes — likely **noisy** | Schema includes runtime/presence fields (`user-presence-status`, `active-calls-total-current`, …) that may bump the field. Verify on cluster before trusting for config delta. |
| Site | Yes — clean | Sites change rarely. |
| Connection | Yes | Plus SIP registration timestamps (different concept). |
| Agent | Yes — **very noisy** | Schema description: "config AND status." Updates on every login/logout/lunch/dispatch. Useless for config-only delta. |
| Meeting, Phoneconfiguration | Yes | |
| Contact, ApiKey, Audiofile | `created-datetime` only | Usable for new-since-checkpoint, NOT for updates. `ApiKey.lastused-datetime` is hour-granular by design ("rounded to avoid overhead"). |
| Domain, Reseller, Phonenumber, Address, AddressEndpoint, AutoAttendant, CallQueue, Answerrule, Timeframe, Dialplan, DialRule, CallBlocking, SmsNumber, Configuration, Image, Template, Conference | NO timestamp | Audit log is the only mechanism. |

Treat any entity-level `last-modified-datetime` as a hint, not a contract; validate against `/auditlog` for the load-bearing cases.

**Time format**: canonical is RFC 3339 UTC (`YYYY-MM-DDTHH:MM:SS.ssZ`). Inputs to `datetime-start` / `datetime-end` accept multiple variants including space-separated and bracket-tagged TZ literals (`2023-11-27T13:00:00-08:00[US/Pacific]`); the API echoes back the format you send. At least one schema (`Subscription.subscription-expires-datetime`) uses a space-separated format without TZ — defensive parsing should try ISO-8601 first, fall back, and never assume strict format match across endpoints. All persisted timestamps are UTC; the `time-zone` field on User/Site/Domain is for display, not interpretation.

**Delivery mechanism — see § 8.** This section describes what the audit log
*is* and how to interpret events from it. For how those events reach this
tool — webhook subscription registration, payload signing, idempotency,
retry semantics, and the fallback path through `/auditlog` polling for
backfill and gap recovery — see § 8 (Webhooks / events).

---

## 7. Entity relationships

```
Domain (root)
├── User
│   ├── Device (binding) ── references → Phone (in inventory)
│   ├── PhoneNumber (assigned)
│   ├── Contact (personal)
│   ├── Address (emergency, user-scoped)
│   ├── AnswerRule ── references → Timeframe
│   ├── Timeframe (user-scoped)
│   └── AutoAttendant (user-scoped)
├── Phone (MAC inventory, domain-level)
├── PhoneNumber (DID, may belong to user, site, or queue)
├── Site (branch office)
├── Contact (shared, domain-level)
├── AddressEndpoint (E911 routing) ── references → Address
├── Connection (SIP trunk)
├── CallQueue ── members reference → User
├── AutoAttendant (domain-level)
├── BlockedNumber
└── Timeframe (shared, domain-level)
```

Hard ordering constraints when migrating:
1. Domain must exist before anything inside it.
2. User must exist before any User-scoped child (devices, contacts, addresses, answer rules, timeframes, AAs).
3. Phone (inventory MAC) must exist before a user-device binding can reference it.
4. Emergency Address must exist before an Address Endpoint that references it.
5. Timeframe must exist before an Answer Rule keyed to it.
6. Site / Connection / Call Queue have no strict prereqs beyond Domain.

---

## 8. Webhooks / events

This section describes the **delivery mechanism** for change events. § 6.17
describes what those events conceptually are (audit log entries) and how the
sync pipeline consumes them. § 8 covers how they arrive: the wire protocol,
the subscription model, and the receiver-side requirements that make
webhook-driven sync actually reliable. Implementation design — endpoint
topology, queueing infrastructure, scaling, monitoring — lives in
`ARCHITECTURE.md` § 12.

The prior codebase did not exercise webhooks at all; sync was poll-based
against `/auditlog`. The rewrite shifts ongoing delivery to webhooks while
retaining `/auditlog` polling for backfill and gap recovery. This is a
deliberate change in this rewrite.

### 8.1 What v45 OpenAPI documents

The endpoints and schemas exist; the runtime semantics are not fully
reverse-engineered from the OpenAPI alone.

| Method | Path | Purpose |
|---|---|---|
| GET / POST / PUT / DELETE | `/subscriptions` | Global subscription management |
| GET / POST / PUT / DELETE | `/domains/{domain}/subscriptions` | Per-domain subscription management |

The `Subscription` schema includes at minimum an `expires-datetime` field —
subscriptions are time-bounded, not perpetual. Renewal is the receiver's
responsibility.

Per **Gotcha #24**, `Subscription` is in the POST → 409 → PUT family. This
matters for registration: a subscription registration call is not a simple
idempotent POST. The pattern is:

```
1. POST /domains/{domain}/subscriptions with the subscription payload
2. If 201/200: registration succeeded
3. If 409 Conflict: a matching subscription already exists; capture the
   existing subscription identifier and PUT to update it in place
4. Never retry the POST blindly on 409 — that loops without progress
```

The registration flow must implement this pattern explicitly. Subscription
registrations performed at this tool's startup, during tenant onboarding, or
during recovery from a registration-state mismatch all funnel through the
same POST-409-PUT helper.

### 8.2 What the developer asserted (operator-level knowledge)

The developer review confirmed that NetSapiens supports webhooks for audit
log change detection — webhook subscriptions can target the audit log as the
event source. This is operator-level knowledge that is not evident from the
v45 OpenAPI alone. The architectural posture below depends on this assertion
holding for the operators this tool will deploy against; if a specific
destination operator has disabled or doesn't expose webhook delivery, the
fallback is `/auditlog` polling (see § 6.17).

### 8.3 What needs Phase 2 verification against a live cluster

**This subsection is the Phase 2 checklist for engineers picking up webhook
work.** Every item here is unknown until verified against a live cluster.

- **Payload format on delivery.** Likely matches the `Auditlog` row schema
  documented in § 6.17 (`timestamp-datetime`, `action-type`, `target-host`,
  `target-domain`, `target-user`, `target-object`, `auditlog-details`),
  but verify. Webhook payloads from many platforms wrap the underlying
  record in an envelope (event ID, event type, delivery metadata); whether
  NetSapiens does this is unknown.

- **HMAC signature scheme.** Specifically: which header carries the
  signature, which algorithm computes it (HMAC-SHA256 is the modern
  default but not guaranteed), what string is signed (raw body, body +
  timestamp, canonicalized form), and how the shared secret is
  distributed at subscription registration time. Receiver validation
  cannot proceed without these.

- **Subscription registration handshake.** Whether registration is a
  single POST that's immediately active, or requires a confirmation step
  (verification token echoed back, similar to Slack's URL verification
  challenge). Affects whether the receiver endpoint must handle a
  challenge request type distinct from event delivery.

- **Retry semantics on receiver failure.** What HTTP responses the source
  treats as success vs. failure, the backoff schedule, the retry budget,
  and whether failed deliveries land in any kind of dead-letter that
  the receiver can subsequently poll. Affects how aggressively the
  receiver must succeed on the first delivery vs. relying on retry.

- **Idempotency key mechanism.** Whether the platform provides a stable
  event identifier in the payload that the receiver can use as a dedupe
  key, or whether the receiver must derive one (e.g., hash of
  `target-host + target-domain + target-object + target-user +
  timestamp-datetime`). Critical for at-least-once delivery, which most
  webhook systems are.

- **Delivery ordering guarantees.** Most webhook systems are at-least-once
  with no ordering guarantee; events affecting the same entity can arrive
  out of order. Whether NetSapiens deviates from that default is unknown.
  Receiver design assumes no ordering until proven otherwise — the
  fetch-current-state step in § 6.17 makes the sync pipeline tolerant of
  out-of-order delivery, since reconciliation always queries current
  entity state rather than applying deltas.

- **`expires-datetime` default lifetime and renewal semantics.** How long
  the default subscription lifetime is, the renewal pattern (PUT with
  new expiry? Re-POST after deletion?), and whether subscriptions
  auto-expire silently or emit a final notification. Affects the
  receiver's renewal scheduler — must run well before expiry, with
  margin for renewal-call failures.

### 8.4 Architectural posture

**Ongoing delivery: webhooks.** Subscriptions are registered per source
domain (`/domains/{domain}/subscriptions`) at the point a migration
configuration is activated for that domain. Events flow to a receiver
endpoint exposed by this tool, validated, queued, and processed through
the § 6.17 sync pipeline.

**Backfill and gap recovery: `/auditlog` polling.** Polling is not the
ongoing-delivery mechanism but it is the only reliable backfill mechanism,
because webhook history is not queryable — once a webhook delivery fails
past its retry budget, the event is gone from the wire. `/auditlog`
polling is used for:

- **Cold start** — when a new source domain is brought under management,
  before its first webhook delivery has fired
- **Subscription gap** — the window between subscription expiry and
  renewal, or between deactivation and re-activation
- **Missed-event recovery** — when the receiver detects a discontinuity
  (out-of-band signal, downstream reconciliation flagged a missing
  entity), `/auditlog` polling fills the gap
- **Periodic full-scan reconcile** — the mandatory infrastructure
  described in § 6.17, which uses entity enumeration rather than
  audit-log queries but follows the same conceptual pipeline

The receiver design must treat webhook delivery and audit-log polling
as two paths into the same sync pipeline, not as separate sync strategies.

**This design tolerates out-of-order webhook delivery natively.** Because
the sync pipeline (§ 6.17 step 4) always fetches current entity state
rather than applying event-encoded deltas, multiple events affecting the
same entity can arrive in any order without producing incorrect outcomes
— the final fetch resolves to ground truth regardless of arrival
sequence. This is a load-bearing property of the architecture, not an
incidental one: it is the reason webhook delivery is viable here at all
without sequencing infrastructure on the receiver side.

### 8.5 Receiver requirements and lifecycle management

The following requirements must be in place **before** any webhook
subscription is registered against a live source. Registering subscriptions
against a receiver that does not satisfy these requirements is a correctness
hazard, not a performance optimization opportunity.

- **HMAC validation in middleware, before any business logic.** Signature
  validation happens at the request-handling boundary. An unvalidated
  request never reaches the queue, the database, or any code path that
  could be influenced by attacker-controlled payload content. The exact
  algorithm and header are Phase 2 verification items (§ 8.3); the
  *placement* of validation is not negotiable regardless of those details.

- **Idempotency keyed on a stable event identifier.** Each delivered event
  is checked against a recently-seen-events store (Redis, with TTL
  matching the source's retry budget plus margin) before being enqueued.
  Duplicate deliveries — which at-least-once delivery semantics make
  routine, not exceptional — are detected and acknowledged without
  re-processing. Whether the event ID is platform-provided or
  receiver-derived is a Phase 2 verification item (§ 8.3); the
  *requirement to dedupe* is not.

- **Queue-and-acknowledge pattern.** The receiver enqueues the validated,
  deduplicated event and returns a 2xx response immediately. Processing
  happens asynchronously on workers consuming the queue. The HTTP
  response time to the source is bounded by validation + enqueue, not
  by downstream processing — typically under 100ms. This matters
  because most webhook systems impose a short delivery timeout
  (commonly 5–10s); slow receivers trigger retries, which trigger
  duplicates, which the idempotency layer must absorb. Keeping the
  receiver fast keeps the duplicate rate low.

- **Dead-letter queue for events that fail validation or processing
  after the retry budget.** Validation failures (bad signature,
  malformed payload) and processing failures past the retry budget
  do not get silently dropped — they land in a DLQ with the original
  payload, the failure reason, and full request context. Operator
  review of the DLQ is part of the operational discipline; an
  unmonitored DLQ is equivalent to silently dropping events.

- **Structured logging on every receive with correlation ID.** Every
  receive logs at minimum: source IP, signature validation result,
  event identifier (or derivation), target entity tuple, processing
  outcome (enqueued / deduped / DLQ'd), and a correlation ID that
  follows the event through queue → worker → sync pipeline. This is
  the only mechanism for tracing "an event arrived, what happened to it"
  end-to-end. Implementation lives in `ARCHITECTURE.md` § 12.

- **Renewal scheduler.** Subscription `expires-datetime` must be tracked
  and renewals scheduled with operational margin against expiry. Specific
  threshold calibrated in Phase 2 against observed subscription lifetimes,
  observed renewal-call latency, and observed renewal failure rates —
  starting default of renewing when 25% of lifetime remains is reasonable
  but should be revisited once real data exists. A subscription that
  expires before renewal is a gap; gaps are recovered via `/auditlog`
  polling (§ 8.4) but should be rare-by-design rather than rare-in-practice.

### 8.6 Relationship to other sections

- **§ 6.17 (Audit log)** — describes what events are and how the sync
  pipeline consumes them. § 8 describes only how events arrive. Once
  delivered and validated, all subsequent processing follows § 6.17.

- **§ 12 (What the old code did NOT exercise)** — currently lists
  `/subscriptions` and `/domains/{d}/subscriptions` as
  documented-but-unverified. With § 8 in place, that line should point
  at § 8 rather than describe these endpoints as unexercised; they are
  now load-bearing in the rewrite design. (Edit to § 12 is tracked
  separately.)

- **Gotcha #24** — `Subscription` is in the POST-409-PUT entity family.
  § 8.1 documents how that pattern applies to subscription registration
  specifically.

- **`ARCHITECTURE.md` § 12 (Webhook receivers)** — implements the
  protocol described here. Endpoint topology, queue infrastructure,
  worker scaling, DLQ design, monitoring, and the renewal scheduler
  job all live there. § 8 specifies what; ARCHITECTURE § 12 specifies how.

---

## 9. Media (voicemail, greetings, MOH, AAs, recordings)

The old code marked all of this **planned** and never shipped any media work. The v45 OpenAPI defines a clear, consistent surface. Reference: all paths under `/ns-api/v2`.

### 9.1 Endpoint paths

**Voicemail messages — read-only** (deposits come from calls, not API uploads):

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/users/{user}/voicemails/{folder}` | List → `Audiofile[]` |
| GET | `/domains/{domain}/users/{user}/voicemails/{folder}/count` | |
| GET | `/domains/{domain}/users/{user}/voicemails/{folder}/{filename}` | Fetch metadata |
| DELETE | `/domains/{domain}/users/{user}/voicemails/{folder}/{filename}` | |
| PATCH | `/domains/{domain}/users/{user}/voicemails/{folder}/{filename}/forward` | |
| PATCH | `/domains/{domain}/users/{user}/voicemails/{folder}/{filename}/save` | |

`{folder}` ∈ {`new`, `saved`, `trash`}. `{filename}` is server-assigned, ends in `.wav`. **There is no POST** — you cannot inject a voicemail message via the API.

**Greetings — per-user, indexed slots:**

| Method | Path | Purpose |
|---|---|---|
| GET / POST | `/domains/{domain}/users/{user}/greetings` | List / create |
| GET | `/domains/{domain}/users/{user}/greetings/count` | |
| GET / PUT / DELETE | `/domains/{domain}/users/{user}/greetings/{index}` | Slot CRUD |

**MOH — domain-level and user-level, same indexed pattern:**

| Method | Path | Purpose |
|---|---|---|
| GET / POST | `/domains/{domain}/moh` | Domain MOH |
| GET / POST | `/domains/{domain}/users/{user}/moh` | User MOH |
| PUT / DELETE | `.../{index}` | Slot CRUD |

**Auto attendant prompts** — see §6.11. Keyed by `starting-prompt` string.

**Recordings — read-only by call-id:**

| Method | Path | Purpose |
|---|---|---|
| GET | `/domains/{domain}/recordings/{callid}` | |
| GET | `/domains/{domain}/users/{user}/recordings/{callid}` | |

**Hold messages** (comfort announcements over MOH) appeared in v44.x but are **not in v45 OpenAPI** — version-dependent; verify against `GET /version` before relying on them.

### 9.2 Three upload modes

For greetings and both flavors of MOH, the same POST/PUT path overloads three distinct request bodies, picked by `Content-Type` and body shape.

**Mode 1 — TTS** (`Content-Type: application/json`):

```jsonc
{
  "synchronous": "yes",
  "index": 2,
  "script": "Thanks for calling Acme. Press 1 for sales.",
  "voice_id": "en-US-Wavenet-C",
  "voice_language": "en-US"
}
```

The server synthesizes via Google-style voices. `script` is required.

**Mode 2 — `multipart/form-data`** (true file upload):

```
script="Description of the audio"
File=@/path/to/file.wav         (binary)
index=2                          (omit on POST to auto-assign slot)
convert=yes                      (transcode to canonical format)
synchronous=yes                  (REQUIRED — easy footgun)
```

**Mode 3 — JSON + base64** (`Content-Type: application/json`, `MediaRequest` schema):

```jsonc
{
  "synchronous": "yes",
  "index": 2,
  "script": "Description",
  "convert": "yes",
  "encoding": "audio/wav",
  "base64_file": "UklGRpw7AAB...."
}
```

`base64_file` must contain no line breaks or spaces. There is no raw-binary `PUT` mode.

`synchronous=yes` returns 200 with the created/updated `Audiofile` JSON. Without it, you get 202 Accepted and must re-read to confirm.

### 9.3 How stored files are referenced

The model is **path + index**, never opaque asset GUIDs:

- **`Audiofile` primary key is `ordinal-order`** — the integer slot you used as `{index}` on upload. The `filename` field is server-assigned (`.wav`) and stable, but you address the resource via the index in the URL.
- **Active VM greeting** is selected via `User.voicemail-greeting-index: integer`. Slot 0 = system-generated "[name] is not available"; slots 1..N = uploaded greetings.
- **Auto attendants** key on `starting-prompt` (string identifier unique within `(user, dial-plan)`). List responses surface `read-path` for constructing the GET URL. Sub-tier prompts cascade via the nested `AutoAttendantTier` structure, which references prompts and option targets by ID/path — never opaque GUIDs.
- **MOH and queues**: domain-level MOH is enabled via `Domain.music-on-hold-enabled`, with audio drawn from the indexed slots in `/domains/{d}/moh`. There is no per-queue MOH-file pointer in the v45 `CallQueue` schema — queues inherit the domain set, with behavior toggles like `callqueue-force-full-intro-playback`. User-level MOH (`/users/{u}/moh`) overrides for that user's calls.

The stable handle for sync is `(domain, user|null, type, index)`.

### 9.4 Binary access — by URL, not inline

Metadata responses surface URLs; bytes live one fetch deeper:

- `Audiofile` has `file-access-url` — the playback URL.
- `RecordingOld` has `url` plus `time` (a time-bound reference token; URLs may expire).

The list/read endpoints themselves return `application/json` metadata only. To get the bytes, authenticated-GET the URL from the metadata. `Accept: audio/wav` on the metadata path will not return audio.

### 9.5 Format and size constraints

- Accepted upload formats: WAV and MP3 (`audio/wav`, `audio/mp3`).
- `convert: "yes"` transcodes server-side to the canonical playback format (PCM µ-law 8 kHz mono). Without it, the file must already be in the canonical format or playback will fail.
- Stored files always end in `.wav` after conversion.
- Per-user storage quota: `User.limits-max-data-storage-kilobytes` covers voicemail + greetings + fax storage combined.
- No documented hard upload byte cap. Spectrum/Stratus portals impose a 3 MB UI cap (portal convention only). Practical limit is the cluster reverse-proxy `client_max_body_size` plus the user's quota; safe operating range is WAV/MP3 ≤ 5 MB with `convert=yes`.

---

## 10. Wrapper abstractions worth re-implementing (behaviors only)

The old code built four reusable layers. A rewrite should plan around the same shape:

1. **HTTP client** — bearer-token injection (OAuth or API key), URL normalization (§2.1), path-param URL encoding, JSON request/response, empty-body-as-`{}` (§3.4), status-code-to-error mapping (§5.1).

2. **Pagination + collection extraction** — generic helper that takes (endpoint URL, preferred wrapper keys) and returns a flat array, transparently handling §3.3's many envelope shapes and §4's offset loop.

3. **Field normalizer** — multi-key lookup (`stringValue(record, "first_name", "firstName", "first")`), with parallel helpers for numbers (string-coerced) and booleans (boolean-or-`"yes"`/`"no"`-coerced). See Gotchas #10–12.

4. **Migration job runner** — orchestrates dry-run-then-write, persists checkpoints to a DB so jobs can resume, supports cancellation via a `status: "cancelled"` flag the worker checks between rows, and emits heartbeats. The old code mapped each entity through normalize → diff against target → create-or-update.

A rewrite is free to drop the per-workspace credential storage if it's a single-tenant tool; that complexity was migration-product-specific, not API-specific.

---

## 11. Gotchas & non-obvious workarounds

**These are the most valuable findings — the old code paid for each one in production debugging.**

### #1 — The `"Array"` sentinel
Some `device-provisioning-*` fields arrive from the (PHP-based) source API as the literal JSON string `"Array"` instead of an actual array. If forwarded into a write payload, the target stores `"Array"` as the SBC label (or similar), which is unresolvable; the Edit Phone modal will then complain that the API failed to return the outbound proxy.

**Fix**: when assembling any phone provisioning write payload, drop every field whose value is exactly the string `"Array"`. The target will inherit the correct value from the inventory record.

### #2 — Empty body after 2xx is success
DELETE and some minor writes return HTTP 200 with an empty body. Never `JSON.parse` blindly. Trim the body first; if empty, return `{}`.

### #3 — Phantom devices: minimal payload wins
**Symptom**: ~97% of phones got created in domain inventory but never attached to users. POSTs to `/domains/{domain}/users/{user}/devices` with a full `device-provisioning-*` + `device-models-*` payload returned 200, but no binding row appeared.

**Cause**: The target API silently rejects rich payloads on this endpoint.

**Fix**: bind with the absolute minimum — `synchronous`, `device`, `device-provisioning-mac-address`. The target will look up the MAC in its own inventory and inherit brand, model, SIP URIs, SBC, codec, transport, everything. This matches the portal's own "Add Device" flow.

A separate fix-up job after a migration finds orphaned MACs in inventory (no user-device binding) and reattaches them with this minimal payload.

### #4 — Use PUT for rebind, not DELETE+POST
Phantom user-device records (rows that exist with a null MAC) cannot be reliably fixed with DELETE-then-POST — there's an async race in the platform's recreation path. Use PUT on the existing record with `device-provisioning-mac-address`, `device-provisioning-line: "1"`, and (optionally) `device-models-model`. PUT works whether the existing record is shell-only or has a stale null MAC.

### #5 — OAuth scope vs. visibility
A successful OAuth password grant does not guarantee full visibility into every domain or every user. The old code observed cases where domain metadata reported 500 users but `GET /domains/{domain}/users` returned 50. There is no programmatic way to discover this from the token response — you only learn about it by comparing counts against domain metadata.

**Recourse**: use a higher-privilege API key (server-to-server) for read-side operations; mark dry-runs with a "scope-suspicious" warning when fetched count ≠ reported count; surface to a human operator.

### #6 — User Address vs. Address Endpoint are different entities
- `/domains/{domain}/users/{user}/addresses` (or `/domains/{domain}/addresses?show_all_personal=yes`) is the user-scoped emergency address.
- `/domains/{domain}/addresses/endpoints` is a domain-level E911 routing target.

They look similar in field shape but are not interchangeable. Endpoint records reference an address record by `emergency-address-id`. Migrate addresses first, endpoints second.

### #7 — Blocked-number E.164 normalization
The blocked-numbers endpoint requires E.164. Source data is messy — 10-digit, 11-digit, mixed punctuation. Normalize on write:
- Strip non-digits.
- If 10 digits → prepend `+1`.
- If 11 digits starting with `1` → prepend `+`.
- Otherwise → prepend `+` to whatever digits remain.
- If the input already starts with `+`, pass it through.

### #8 — Source-domain references inside string fields
SIP URIs, dial rules, and other config strings often embed the source domain (`sip:user@source.mv`). When writing to the target, recursively replace source domain occurrences with the target domain in every string field of the payload — case-insensitive match, preserving everything else.

### #9 — `show_all_personal=yes` for personal addresses
`GET /domains/{domain}/addresses` returns only domain-level rows. To get user emergency addresses through this endpoint, add `show_all_personal=yes`. Without it, the user-scoped addresses are invisible at the domain level.

### #10 — Field naming churn (snake_case ↔ camelCase ↔ hyphenated)
The same logical field can arrive as `first_name`, `firstName`, `firstname`, or `first` depending on entity, version, and endpoint. Hyphenated forms (`name-first-name`) appear primarily in **write** payloads. Read normalizers should try multiple aliases and take the first non-empty value. Write payloads should consistently use the hyphenated form.

### #11 — Numbers arrive as strings
`callqueue-agent-dispatch-timeout-seconds: "30"` is normal. Coerce strings to numbers on read; default to 0 (or null, depending on field) when unparseable.

### #12 — Booleans arrive as `true | false | "yes" | "no" | undefined`
`is-active`, `enabled`, etc. show up in any of these forms across entities and versions. Accept all three; preserve nullability when the field is genuinely missing.

### #13 — Collection envelope unwrapping
A list endpoint may return any of: a bare array, an entity-named wrapper (`{ users: [...] }`), an object map keyed by ID, or a generic wrapper (`data` / `items` / `results`). Unwrap with this priority: caller-provided keys → generic keys → first array found in object values. When the response is an ID-keyed map, synthesize a stable identifier on each record so the key isn't lost.

### #14 — Pagination stop condition
No total-count, no cursor. Stop when a page returns fewer items than `limit`. Apply a hard upper bound (the old code used 200 pages) so a misbehaving endpoint doesn't loop forever.

### #15 — Changes-only sync should be driven by `/auditlog`, not entity timestamps
Re-running a full sync is slow. The old code attempted "changes only" by comparing per-entity timestamp fields (`last-modified-datetime`, `last_modified_datetime`, `updated-datetime`, `updated-at`) against a checkpoint. That approach is incomplete in v45: most config entities (Domain, Phonenumber, AutoAttendant, CallQueue, Answerrule, Timeframe, DialRule, CallBlocking, …) have no `last-modified-datetime` at all (§6.17.1), and the ones that do (User, Agent) are noisy from runtime/state changes. The architecturally correct mechanism is `GET /auditlog?datetime-start=<checkpoint>` (§6.17). Drive incremental sync from the audit log; treat per-entity timestamps as hints, not a contract; full-scan reconcile per domain weekly to catch drift the audit log might miss.

### #16 — Always dry-run domains before user/phone writes
Operationally critical: before creating users, phones, numbers, etc. on the target, run a domains dry-run that classifies each source domain as `create` / `exists` / `conflict` / `error`. Block downstream writes until a human approves the create list. This prevents the silent-failure mode where you try to create users in domains that don't exist yet.

### #17 — Default voicemail PIN on user create
The old code always set `voicemail-login-pin: "2468"` on user creation. Reason: some platforms refuse to initialize voicemail without a PIN, and a known default is easier than blocking the migration. Real PINs are reset post-migration.

### #18 — Required `service-code` defaults
Sites need `service-code: "system-site"`. Connections need `service-code: "system-connection"`. The old code injected these when source data didn't include them.

### #19 — Login username derivation
If a source user has no `login_username`, derive it as `{user}@{targetDomain}`. SIP authentication needs a fully-qualified login.

### #20 — Email derivation
If source email is missing or doesn't look like an email, derive it as `{loginUsernameLocalPart}@{targetDomain}`. Required field, can't be empty.

### #21 — Contact identity is a hunt
A single contact record may have its display name in any of: `displayName`, `display_name`, `name`, `full_name`, `fullName`, or it may be nowhere — in which case construct from `first_name` + `last_name`, or fall back to email, or to phone, or finally to contact ID. Write code defensively.

### #22 — Duplicate detection during sync
If the same logical row appears more than once in source (e.g., two domains with the same name from a misconfigured response), mark it as a conflict and skip. Manual operator review only — never auto-pick a winner.

### #23 — Long jobs need heartbeat + cancellation
The old runner emitted heartbeats every N rows and checked a `status: "cancelled"` flag between rows so an operator could stop a stalled migration without killing the worker. A `JobCancelledError` was thrown on cancel and the runner did not auto-resume.

### #24 — Idempotent writes: read-first or inverse, depending on what the spec promises
For idempotent target writes, two patterns are valid:

- **Read-first** (preferred default): GET first; on 404, POST; on 200, compare and PUT only if different. For domains specifically, `GET /domains/{d}/count` is the platform-blessed exists-check (§6.1) — its operation summary is literally "Check if Domain Exists" and it's deliberately cheap. Read-first is the only safe pattern for endpoints where 409 on duplicate is NOT documented (dial rules, answer rules, auto attendants, agents, devices, greetings, MOH, contacts).
- **Inverse** (POST → 409 → PUT): valid only for endpoints that explicitly document 409 on duplicate — domains, users, sites, addresses, phonenumbers, resellers, subscriptions, config-definitions, video/host resources (~26 endpoints in v45). The 409 body is the standard `{ code, message }` `ErrorResponse` — trust the status code, don't pattern-match the message.

There is no upsert primitive — no PATCH-creates-if-missing, no `If-None-Match`. You either compute existence yourself or rely on the documented conflict response. Read-first additionally surfaces "exists and differs from intent" as a third case, which the inverse pattern blindly overwrites.

### #25 — Stale-null-MAC shells
A user-device record can exist with `device-provisioning-mac-address: null` (a "shell" device). The fix is a PUT that fills in the MAC — the platform re-links the shell to inventory. This is decoupled from device creation: a shell can exist without ever having had a MAC.

### #26 — `synchronous: "yes"` keeps writes deterministic
Async (202) writes are harder to retry/resume because you don't know whether the queued work succeeded. The old code defaulted to `synchronous: "yes"` for every write so 200 means done, 4xx/5xx means failed, no in-between.

### #27 — Connection creates are global, not domain-scoped
`POST /connections` is the create path even for a domain-scoped connection. The body must include a `domain` field. The list/read paths are domain-scoped (`/domains/{domain}/connections`).

### #28 — Reorder endpoint takes an array body
`PUT /domains/{domain}/users/{user}/answerrules/reorder` expects an array, not an object. Easy to get wrong if the rest of the rule API led you to expect objects.

---

## 12. What the old code did NOT exercise

What's NOT in the old codebase and is NOT specified in §6 either — re-derive from NetSapiens docs before depending on it:

- Call detail records (CDRs) / call history retrieval — endpoints exist (`/cdrs`, `/domains/{d}/cdrs`, plus statistics) but were not exercised.
- Webhooks / event subscriptions — `/subscriptions` and `/domains/{d}/subscriptions` were not exercised in the old codebase; the rewrite uses them as the primary delivery mechanism for change events. See § 8 for the protocol and `ARCHITECTURE.md` § 12 for the implementation design.
- OAuth refresh-token flow — the OpenAPI defines a refresh grant but the old code re-ran the password grant instead.
- The full auto-attendant option-tree (`AutoAttendantTier` keypress routing) was not fully exercised end-to-end.
- SMS / messaging (`Messagesession`) and meeting (`Meeting`) entities — endpoints exist; not exercised.
- Brand / template / image management (`Brand`, `Template`, `Image`) — endpoint listings exist but schemas were not verified against v45.

---

## 13. Resolved findings — what the open questions yielded

The previous version of this spec ended with ten open questions. They were resolved against the v45 OpenAPI; their answers have been folded into the relevant sections above. Cross-reference for reviewers:

| Original question | Resolved in |
|---|---|
| 1. OAuth scope limits / visibility detection | §1.1 (token response shape including `scope`), §1.5 (tilde endpoints, scope-detection flow) |
| 2. Media handling — paths, encoding, references | §9 (full media surface, three upload modes, path+index reference model) |
| 3. Answer rule full feature set | §6.13 (twelve feature blocks, prefix-encoded parameters, User-side companion fields) |
| 4. Call queue agents — sub-resource or property? | §6.12.1 (independent sub-resource, composite keys, three orthogonal state axes) |
| 5. Number filter / dial rules — endpoint and payload | §6.16 (three orthogonal resources: dialplans/dialrules/number-filters/dialpolicies; deterministic base64 ID; 26-value application enum) |
| 6. Backup / restore — per-version variations | §6.15.1 (corrected paths — `PUT /restore`, not `PUT /domains/{d}/restore`; two-step gated flow; same-domain only; no portable export) |
| 7. Rate limits — what's enforced | §5.4 (none documented; self-throttle per destination platform host via Redis-backed token bucket, 5 RPS conservative default, configurable per credential row; minimum-wins for shared-host conflicts; exponential backoff + jitter; latency-drift alerting; heavy-ops single-flight) |
| 8. Source timestamps — entity inventory | §4.2, §6.17, §6.17.1, §8 (no server-side `modified-since`; sync pipeline is delivery-agnostic; ongoing delivery via webhooks per §8 with `/auditlog` polling as backfill and gap-recovery path; per-entity timestamp inventory with noise warnings; mandatory periodic full-scan reconcile) |
| 9. Async (202) write path — required anywhere? | §3.5 (it's geo-replication timing, not a job queue; 202 is terminal; no bulk endpoints exist; sync as the consistency default) |
| 10. Domain create idempotency | §6.1, Gotcha #24 (POST returns 409 on duplicate; `GET /domains/{d}/count` is the blessed cheap exists-check; ~26 endpoints document 409, rest require read-first) |

Two corrections to the previous version of this spec, in addition to the resolutions above:

- **Default page size** is 50, not 500 (§3.2, §4). The old wrapper's choice of 500 worked because the server tolerates large `limit` values, but the documented default is 50.
- **Restore path** is `PUT /restore` with the domain identified in the body, NOT `PUT /domains/{domain}/restore` (§6.15.1).

---

*End of spec. v45-aligned. The previous version was compiled from a prior NetSapiens migration codebase; this revision incorporates findings from the v45 OpenAPI and operational testing.*
