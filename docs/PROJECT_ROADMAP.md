NetSapiens Migration Tool — Project Roadmap
Purpose: A flat, reference-friendly map of every phase, sub-phase, and major substep in the build. Use this to track progress, brief new contributors, and orient yourself when you come back after time away.
Status legend:

✅ Complete and committed to git
🔄 In progress
⏳ Planned, not started
❄️ Deferred to a later phase

Last updated: May 11, 2026 (Phase 1.3 complete, spec updates in progress)

Phase 0 — Specs (Foundation) ✅
The four documents that define what we're building. Locked at the start of the project so every subsequent phase reads from the same authoritative source.
Deliverables:

docs/PRODUCT_SPEC.md — what the app does, screen by screen, user flow by user flow
docs/ARCHITECTURE.md — tech stack, AWS infra, security model, repo layout
docs/DATA_MODEL.md — every Postgres table, column, relationship, enum, index
docs/NETSAPIENS_API_SPEC.md — knowledge extracted from prior migration codebase (auth, endpoints, gotchas, entity relationships)

Sub-steps:

✅ Extracted API knowledge from old project into NETSAPIENS_API_SPEC.md
✅ Resolved 10 open questions about NetSapiens API behavior
✅ Wrote Product Spec defining users, roles, screens, migration flow gates
✅ Wrote Architecture Spec choosing Python/FastAPI + React + Postgres + Celery on AWS Fargate
✅ Wrote Data Model Spec for 12 tables with tenant scoping rules
✅ Committed all four to git as immutable reference

Commit: 3f008f0 Phase 0: locked spec documents

Phase 1 — Scaffolding ✅
The monorepo skeleton that boots cleanly on a Mac and in CI. No business logic — just the structural foundation everything else builds on.
Deliverables:

Monorepo with apps/api/ (FastAPI) and apps/web/ (React+TypeScript+Vite)
Docker Compose for local Postgres 16 + Redis 7
justfile wrapping common dev commands (just dev, just test, just lint)
Pre-commit hooks (ruff, eslint, prettier)
GitHub Actions CI workflow
Working /health endpoint and placeholder home page

Sub-steps:

✅ Initialized git repo, moved specs into docs/
✅ Set up Python backend with uv, FastAPI 0.118, structlog, async SQLAlchemy
✅ Set up React frontend with pnpm, Vite 8, TypeScript, Tailwind v4, TanStack Query
✅ Configured Docker Compose for local Postgres + Redis
✅ Authored justfile with install, dev, test, lint, format recipes
✅ Wired pre-commit (ruff, ruff-format, eslint, prettier, file checks)
✅ Added GitHub Actions CI workflow (lint + tests on PR)
✅ Verified end-to-end: just dev boots cleanly, both ports respond, tests pass

Commit: 856bebe Phase 1 scaffold: monorepo, FastAPI + React, dev tooling, CI

Phase 1.1 — Database Foundation ✅
The Postgres schema, SQLAlchemy models, and tenant-scoping enforcement that every later phase depends on.
Deliverables:

6 tables created via Alembic: tenants, users, invitations, platform_credentials, domain_mappings, audit_log
5 Postgres enums (tenant_status, user_role, etc.)
Audit log immutability trigger at DB level
Tenant-scoping ContextVar with auto-injection via SQLAlchemy event listener
22 backend tests passing

Sub-steps:

✅ Configured Alembic for async migrations
✅ Wrote three migration revisions: 001_init_tenancy, 002_credentials_and_mappings, 005_audit_log
✅ Built SQLAlchemy 2.0 async models with mixins (IdMixin, TimestampMixin, SoftDeleteMixin, TenantMixin)
✅ Implemented current_tenant_id_var ContextVar
✅ Implemented do_orm_execute event listener using with_loader_criteria for auto-tenant-filtering
✅ Added Postgres trigger preventing UPDATE/DELETE on audit_log
✅ Wrote tests: model behavior, audit immutability, tenant scoping, migration up/down
✅ Added justfile recipes: db-migrate, db-rollback, db-revision

Commit: Folded into 93c7ec9 (Phase 1.1 + 1.2 squashed together due to pre-commit hook interaction)

Phase 1.2 — Auth0 Integration ✅
Real authentication: clients log in via Auth0 Universal Login, JWT validation happens server-side, role-based access control gates every protected endpoint.
Deliverables:

Auth0 tenant configured (SPA, API, roles, post-login Action, M2M client)
JWT validation middleware with JWKS caching
get_current_user dependency that populates current_tenant_id_var
require_role(role) factory for role enforcement
GET /api/me and GET /api/admin/ping endpoints
just bootstrap-admin EMAIL command for seeding the first admin
React frontend with Auth0Provider, login/logout, protected calls
15 new auth tests passing (37 total backend tests)

Sub-steps in Auth0 dashboard:

✅ Created SPA application
✅ Created API with admin and tenant permissions, RBAC enabled, Allow Offline Access ON
✅ Created uponai_admin and tenant_user roles
✅ Created jody@uponai.com user, assigned uponai_admin role
✅ Created post-login Action injecting tenant_id and roles claims
✅ Configured SPA URLs (Callback, Logout, Web Origins)
✅ Enabled Refresh Token Rotation on SPA
✅ Created M2M application with read:users scope on Management API
✅ Authorized SPA-to-API on Application Access tab (both permissions granted)

Sub-steps in code (backend):
10. ✅ Added PyJWT with JWKS client and 60-min cache
11. ✅ Implemented verify_jwt extracting bearer token, validating sig/iss/aud/exp
12. ✅ Implemented get_current_user with ContextVar set/reset via try/finally
13. ✅ Implemented require_role factory
14. ✅ Built lookup_user_by_email via Management API client_credentials flow
15. ✅ Wrote bootstrap_admin.py script (idempotent first-admin seeding)
16. ✅ Added /me and /admin/ping routes
17. ✅ Wrote tests with locally-minted RSA keypair, monkeypatched JWKS
Sub-steps in code (frontend):
18. ✅ Installed @auth0/auth0-react
19. ✅ Wrote Auth0ProviderWithConfig (memory cache, rotating refresh tokens)
20. ✅ Built useAuth hook surfacing roles + tenant_id from custom claims
21. ✅ Built authedFetch helper auto-attaching JWT to /api/* requests
22. ✅ Updated App.tsx to render auth-aware home page with /me JSON card
Sub-steps in verification:
23. ✅ Ran just bootstrap-admin jody@uponai.com to seed admin row
24. ✅ Logged in via SPA, saw /me data render successfully
25. ✅ Verified JWT in Network tab carries expected claims
Commit: 93c7ec9 Phase 1.2 verified: end-to-end Auth0 login working

Phase 1.3 — Invite Flow ✅
Admin can invite a client by email. Client receives a one-time signup link, completes signup, lands in their own tenant workspace with tenant_user role.
Deliverables:

Admin endpoints to create / list / revoke invitations
Public signup endpoint that creates Auth0 user, assigns role, provisions tenant, creates DB user
Email mock: invite link logged to FastAPI console (real email is Phase 5)
React pages: /admin/invite (admin-only form) and /signup?token=... (public)
React Router integrated; RequireAdmin component gates admin routes
25 new tests (13 invitation, 12 signup) — 62 backend tests passing total

Sub-steps in Auth0 dashboard:

✅ Added M2M scopes: create:users, update:users, update:users_app_metadata, read:roles, create:role_members, delete:users

Sub-steps in code (backend):
2. ✅ Extended Management API helpers: create_user, set_user_app_metadata, assign_role_to_user, delete_user
3. ✅ Built audit helper service for consistent audit_log row construction
4. ✅ Wrote invitations router: POST/GET/POST-revoke endpoints, admin-only
5. ✅ Wrote signup router: GET validate-token + POST complete-signup, public endpoints
6. ✅ Token security: raw token returned only at creation, SHA-256 hash stored in DB
7. ✅ Unified 404 messages on signup endpoints to prevent token enumeration
8. ✅ Slug generation with savepoint-based collision retry
9. ✅ Atomic signup flow with Auth0 hard-delete rollback on partial failure
10. ✅ Backend tests passing (62 total, all 25 Phase 1.3 tests green)
Sub-steps in code (frontend):
11. ✅ Set up React Router with <BrowserRouter> wrapping the app
12. ✅ Extracted current home into HomePage.tsx
13. ✅ Built RequireAdmin route guard
14. ✅ Built InvitePage.tsx with form + copy-link success state
15. ✅ Built SignupPage.tsx with token validation + signup form
16. ✅ Added /signup and /admin/invite routes; 404 fallback
Sub-steps in verification:
17. ✅ Full just lint clean
18. ✅ Frontend typecheck + build clean
19. ✅ Committed and pushed Phase 1.3
20. ✅ Manual end-to-end test: admin invited kaitlin@uponai.com, signed up in incognito, logged in, /me returned tenant_user role with real tenant_id
Commit: d4de42f Phase 1.3: invite flow, signup endpoint, audit service, React routing

Phase 1.4 — Credential Storage ⏳
Encrypted storage of NetSapiens API credentials per tenant, with AWS KMS envelope encryption. The data the migration engine will eventually consume.
Deliverables:

POST /api/credentials to save source + destination NetSapiens API credentials
AWS KMS integration (LocalStack for dev)
Envelope encryption: per-credential-row data encryption key (DEK), encrypted by KMS Customer Master Key
AES-256-GCM ciphertext stored in platform_credentials table
Credential validation by probe call to NetSapiens API on save
Delete credentials (with audit trail of deletion)
React page: add/list/delete credentials
New columns on platform_credentials to support rate limit configuration

Sub-steps:

⏳ Configure LocalStack for local KMS during dev (Docker Compose service)
⏳ Build encryption service: encrypt_credential, decrypt_credential using boto3 + cryptography
⏳ Implement CRUD endpoints with validation probe
⏳ Add rate_limit_rps (INTEGER, nullable) column to platform_credentials via Alembic migration
⏳ Add rate_limit_burst (INTEGER, nullable) column to platform_credentials via Alembic migration
⏳ Update DATA_MODEL.md § 2.4 to document the two new columns
⏳ Build React credentials page with form, list, delete-with-confirm
⏳ Tests covering encryption round-trip, deletion zeroing the ciphertext, validation probe success/failure
⏳ Document the AWS production deployment of KMS keys for ARCHITECTURE.md § 4.4

## Phase 1.4d — Tenant Settings ⏳

Tenant-level configuration screen, beginning with the default end-user password
that gets applied during Phase 3 migrations. Architected as a generic tenant
settings surface so future configurable values (force-change toggle, password
strategy enum, etc.) can land here without re-plumbing.

Deliverables:

- Alembic migration adding `default_user_password TEXT NOT NULL DEFAULT 'Welcome1'` to `tenants`
- Pydantic model update for the new column
- `GET /api/tenant/settings` endpoint returning the current tenant's configuration
- `PATCH /api/tenant/settings` endpoint accepting partial updates (initially only `default_user_password`)
- Audit log entries on settings changes (who changed what, when, from what value to what)
- React tenant settings page (or section in existing settings page if one exists by then) — display, edit, save the default password
- Tests covering the migration, the endpoints, the audit log integration, and the React page's save flow

Out of scope for 1.4d:

- Encryption of the password column — it's plaintext by design (see `PRODUCT_SPEC.md` for rationale)
- Per-user password configuration (CSV upload) — deferred to future phase if/when requested
- Force-change toggle — deferred to future phase if/when requested
- Auto-generated passwords — deferred to future phase if/when requested
- Anything related to actually applying the password during migration — that's Phase 3's transform layer

Manual verification: tenant admin signs in, navigates to settings, changes the default password from `Welcome1` to something else, saves, refreshes, sees the change persisted; an audit row appears in `audit_log` showing the before/after values.

Phase 1.5 — Domain Mappings ⏳
Per-tenant configuration of which source domain maps to which destination domain, with postscript override handling.
Deliverables:

CRUD endpoints for domain_mappings
Validation: postscript override requires destination postscript value
React page: form for source domain, destination domain, same-name toggle, postscript strategy, notes
List view, edit, soft-delete

Sub-steps:

⏳ Build domain mappings router (CRUD)
⏳ Pydantic models with validators for postscript-override required-field rule
⏳ React page with form + list
⏳ Tests covering validation rules + soft-delete + unique-on-not-deleted index
⏳ Manual test: configure a mapping, fetch it back, edit it, soft-delete it


Phase 1.6 — UponAI Theming and UI Polish (in progress)
Eight locked decisions: shadcn adoption, dark-mode only, Inter typography,
global top-nav AppShell, callout + field-help text strategy, custom lightweight
tour, per-error-class taxonomy, mappings form refactor with section headers,
full Phase 1 surface scope. Audience reframe baked in (IT-adjacent users, not
NetSapiens experts).

Phase 1.6a — Foundation ✅
shadcn/ui foundation, AppShell, HomePage refactor, humanizeError taxonomy,
logo integration. Single commit. CI green.

Delivered:
✅ shadcn/ui initialized (New York style) with UponAI theme tokens —
   --primary = UponAI Blue #1070d0, --success = UponAI Green #30b040;
   tokens in apps/web/src/index.css @theme block (Tailwind v4 CSS-first)
✅ 5 primitives: Button, Card, DropdownMenu, Avatar, Skeleton
✅ AppShell with sticky top nav, role-conditional links (tenant_user vs
   uponai_admin), user-menu dropdown, applied at the route level via
   <Outlet />-based layout routes in App.tsx
✅ HomePage refactored: anonymous branch (sign-in landing) + authenticated
   branch (welcome dashboard with 3 tenant setup-status cards or 1 admin
   invite card). JSON dumps, Phase 1 scaffold subtitle, emerald CTAs all
   removed
✅ humanizeError utility with per-error-class taxonomy (404, 401, 403, 500,
   502/503/504, 409, 422, network errors) returning friendly text +
   optional suggested action; integrated into HomePage; integration into
   forms deferred to 1.6b
✅ @/* TypeScript path alias added (tsconfig.app.json + vite.config.ts +
   vitest.config.ts); existing pages stay on relative imports
✅ Internal-page "← dashboard" breadcrumbs removed from 4 pages
   (Credentials, Mappings, Settings, Invite); per-page CTAs kept
✅ UponAI logo at apps/web/public/uponai-logo.png
✅ Fix-up (admin route gating + nav-mark swap + admin card centering):
   RequireTenantUser route wrapper renders an in-place AccessDenied view
   ("Client account required" — same copy as humanizeError's 403/tenant
   branch) so an admin hitting a tenant route doesn't get redirected;
   AppShell nav logo swapped from the full lockup to the mark-only
   /uponai-mark.png at 48×48; admin home card centered with mx-auto
   max-w-md and hero text centered for visual balance
✅ Fix-up 2 (Auth0 silent-auth fallback): useRefreshTokensFallback flipped
   to true so hard-navigation to authenticated routes recovers session
   automatically via the Auth0 SSO cookie instead of redirecting to the
   sign-in CTA. Latent bug since Phase 1.2; surfaced during Phase 1.6a
   AccessDenied smoke test. Tokens still cache in memory only.

Deferred to 1.6b (per plan):
⏳ Form pages (Credentials/AddCredentials/Mappings/MappingForm/Settings/
   Signup/Invite) shadcn migration; emerald cleanup across all pages
⏳ FormCallout + FieldHelp components and integration
⏳ Mappings form refactor (section headers, renamed labels, examples)
⏳ Custom lightweight first-time tour
⏳ humanizeError integration into existing forms
⏳ Mobile hamburger via Sheet primitive
⏳ NotFoundPage humanization sweep


Phase 1.6b-i — Form help foundation ✅
Three foundational components for the page polish pass. No existing
pages modified in this sub-phase; integration happens in 1.6b-ii.

Delivered:
✅ FormCallout — dismissable callout at top of forms, per-callout
   localStorage persistence, graceful degrade on private mode,
   accessible region with aria-labelledby tied to title
✅ FieldHelp — click-triggered popover with help text, attached to
   form labels via HelpCircle icon trigger; touch-friendly (not
   hover-only like Tooltip would be); Escape-dismissable
✅ FormError — shadcn Alert wired to humanizeError(); replaces the
   5 hand-rolled red <div> blocks across forms with consistent,
   audience-appropriate error UX. Notable: the audit surfaced
   SignupPage rendering raw "${status}: ${detail}" — exactly the
   audience-reframe failure mode the principle exists to prevent.
   Centralizing on FormError closes that footgun.
✅ Shadcn primitives added: Popover (Radix) + Alert (no Radix dep)
✅ humanizeError taxonomy unchanged; FormError's href-action branch
   exists for future taxonomy extensions but is currently unreachable
   in 'form' context (commented inline)

Deferred to 1.6b-ii:
⏳ Apply FormCallout, FieldHelp, FormError mechanically across 6
   form surfaces (Credentials, AddCredentials, Mappings, MappingForm,
   Settings, Signup, Invite); audience-reframe copy pass
⏳ 5 existing form test files assert against raw error strings
   (CredentialsPage.test.tsx, MappingsPage.test.tsx, MappingFormPage
   .test.tsx, SettingsPage.test.tsx, AddCredentialsPage.test.tsx).
   When FormError lands in each form, those assertions need updates
   to match humanized text. Expect 5-10 existing test updates in
   addition to net-new integration tests.


Phase 1.6b-ii-a — Tenant page migrations + mappings form refactor ✅
Six tenant page surfaces migrated to shadcn primitives with FormCallout,
FieldHelp, and FormError integration. The mappings form gets a full
aggressive refactor: three sections (Domain configuration / Postscript
handling / Notes) with inline section headers, concrete placeholder
examples (acme.viirtue.com → acme.uponai-voip.com, .mv → .myvoip),
help text under every label, and FieldHelp popovers on confusing fields.

Delivered:
✅ HomePage setup-status cards get UponAI Blue icons (KeyRound,
   ArrowLeftRight, Settings cog) and green CheckCircle2 checkmark
   badges absolute-positioned top-right when configured. Hover
   transition (hover:shadow-md transition-shadow) as a preview of
   1.6b-iii's polish theme.
✅ CredentialsPage migrated: shadcn Card / Badge / Button / AlertDialog;
   FormCallout at top; banner palette migrated to shadcn Alert
   variants (success, warning, destructive).
✅ AddCredentialsPage migrated: shadcn Input / Label / RadioGroup;
   FieldHelp on every field with concrete guidance; FormError
   replaces the hand-rolled red error <div>. MaskedInput kept inline
   (Rule of three not yet met; 3 instances within this file).
✅ MappingsPage migrated: shadcn Card / Button / AlertDialog;
   FormCallout at top with concrete worked example.
✅ MappingFormPage aggressively refactored: 3 sections (Domain
   configuration, Postscript handling, Notes) with inline <h2>
   headers; FieldHelp popovers on every field with concrete examples;
   placeholders match the worked-example domain pairs. Q10 cleanup:
   removed the legacy <main className="min-h-dvh bg-zinc-950">
   wrapper-inside-wrapper artifact from the loading + error states —
   the previous code would have rendered double-chromed inside AppShell
   if either branch hit. Now uses inline Skeleton + Alert primitives
   within the normal page layout.
✅ SettingsPage migrated: shadcn Card / Input / Label / Alert variants;
   FormError integrated; FieldHelp on the password field.
✅ Page banners migrated to shadcn Alert with new success and
   warning variants (alert.tsx extension). Warning variant uses raw
   Tailwind amber until a third consumer warrants a --warning theme
   token (rule-of-three; deferred).
✅ Shadcn primitives added: Input, Label, RadioGroup, Select,
   AlertDialog, Badge, Textarea (7 new). 4 Radix UI deps added.
✅ Form input IDs preserved verbatim (load-bearing for existing tests
   that use document.getElementById accessors). Radio-option text
   strings preserved verbatim ("Yes — same name", "Keep — postscript
   follows", etc.) — audience reframe lives in the help layers
   (FormCallout body, FieldHelp content, placeholders, below-input
   help text, section headers), not in labels/options.
✅ Test updates: ~12 dialog-role assertions changed to alertdialog-role
   in CredentialsPage.test.tsx and MappingsPage.test.tsx; 1 SettingsPage
   test assertion updated for the new FormError-based 422 rendering;
   6 new HomePage tests for icons + configured-state badges (via
   data-testid per the lucide-class-name fragility discipline).

Deferred to 1.6b-ii-b:
⏳ Signup and Invite page migrations
⏳ NotFoundPage humanization sweep


Phase 1.6b-iii — Theme depth refresh + polish layer ✅
Foundational visual depth change. Phase 1.6b-ii-a's smoke test surfaced
that the app read as "functionally polished but visually flat" — cards
and page background were the same shade, AppShell blended into page
chrome, no active nav state, conservative hover treatment. This phase
closes the visual depth gap to match modern SaaS dashboard aesthetics
while preserving the audience-reframe principle.

Re-ordered ahead of 1.6b-ii-b so the auth-flow pages (Signup, Invite,
NotFoundPage) inherit the new theme on their first migration —
avoiding a two-pass migration on those files.

Delivered:

Foundational changes (apps/web/src/index.css):
✅ New --color-card token: lighter zinc tone (hsl 240 5.9% 15%) for
   clear contrast against --color-background. Default treatment for
   all Card primitives.
✅ New --color-card-muted token: preserves the previous --color-card
   value (hsl 240 6% 10%) for intentional dramatic-card treatments
   (FormCallout's brand-accented body, AccessDenied's serious in-app
   state).
✅ New --color-header token: distinct background (hsl 240 10% 6%) for
   AppShell, creating clear visual separation between chrome and
   page content.
✅ --color-popover held at the previous --color-card value (now ==
   --color-card-muted) so FieldHelp popovers and DropdownMenus read
   as overlays sitting ON TOP of the now-lighter cards rather than
   as same-level panels — audit-surfaced semantic distinction worth
   banking ("when a token might 'follow' another, ask if there's a
   semantic reason it shouldn't").

AppShell:
✅ bg-header/95 with backdrop-blur + subtle bottom border
✅ Active nav link state: bg-primary/10 text-foreground rounded pill
   (audit-surfaced reframe — this was a "make existing-but-too-subtle
   state visible" change, not a new feature; previous bg-accent was
   only 12% lightness lift over the bg-background)
✅ Avatar bumped from h-9 (36px) to h-11 (44px); AvatarFallback text
   bumped to text-base

Card visual treatment:
✅ Lighter background (via new --color-card token) for all 7 default
   Card consumers (HomePage status cards + admin card, CredentialsPage
   row + empty state, MappingsPage row + empty state, SettingsPage
   card, AddCredentialsPage form wrapper, MappingFormPage form
   wrapper)
✅ Pronounced hover on interactive list cards (HomePage status cards,
   CredentialsPage rows, MappingsPage rows): shadow-lg +
   border-primary/30 + subtle lift via translate-y-0.5; active state
   releases the lift
✅ FormCallout + AccessDenied get explicit bg-card-muted overrides
   for the dramatic treatment

Pill badges (Badge primitive extended):
✅ MappingsPage: 2 new Badge CVA variants (mode-domain blue,
   mode-postscript amber); modeLabel string now renders as a Badge
   with variant determined by mapping shape (override wins over
   !same_domain_name; both fall through to `secondary`)
✅ CredentialsPage role badges (source/destination): unchanged
   (already migrated in 1.6b-ii-a)
✅ HomePage CheckCircle2 status indicators: unchanged (1.6b-ii-a)

Primary action button 'contrast' variant:
✅ New CVA variant on button.tsx: bg-foreground text-background
   shadow hover:bg-foreground/90. Semantic-token approach auto-
   inverts when light mode is eventually added.
✅ Applied to high-stakes CTAs: "Save credentials" (AddCredentialsPage),
   "Save mapping" (MappingFormPage), "Save" (SettingsPage). "+ Add
   credentials" / "+ Add a new mapping" CTAs stay on UponAI Blue —
   hierarchy: contrast white for "final commit", blue for "go to a
   place."

Polish layer:
✅ Skeleton loading states replacing plain "Loading…" text on
   CredentialsPage (3 rows), MappingsPage (5 rows), SettingsPage
   (2-line card). HomePage already had Skeleton in its status cards.
✅ Polished empty states with KeyRound icon (Credentials) and
   ArrowLeftRight icon (Mappings) — symmetry with HomePage's status-
   card icons reinforces the visual identity. Heading + description
   + primary CTA per state. Both top-of-page Add CTA and empty-state
   CTA preserved (empty state gets the dramatic affordance; top-of-
   page stays accessible after content loads).
✅ HomePage status-card title surgical bump to text-lg (CardTitle
   primitive unchanged; targeted .className override).
✅ RequireAuth + RequireAdmin loading states migrated from pre-shadcn
   zinc tokens to bg-background + Skeleton. The full-page wrapper is
   preserved (correct for the pre-AppShell auth-loading state) but
   uses semantic tokens now.

Tests: 168 → 173 frontend (+5 net new). +3 skeleton-loading
assertions across CredentialsPage / MappingsPage / SettingsPage; +2
empty-state assertions on CredentialsPage / MappingsPage (assert
icon + heading + both Add CTAs); +1 MappingsPage mode-badge variant
assertion; +2 AppShell tests (active-nav bg-primary/10 + avatar h-11
size). 4 prior loading-text assertions ("loading credentials…" etc.)
rewritten to skeleton-testid queries.

Theme tokens stay zinc-based — UponAI Blue + Green continue to do
the brand-color work; palette switch deferred to Phase 5+.

Banked observations:
- "Active state already exists, it's just invisible" — the audit's
  pre-phase check prevented over-engineering. The fix was a CSS
  variable choice, not a new feature.
- "When a token might 'follow' another, ask if there's a semantic
  reason it shouldn't." Popover staying at the previous --color-card
  value (the overlay metaphor) is design-sensitive thinking that
  pays off in feel.

✅ Fix-up (avatar prominence + brand presence in chrome): Avatar bumped
   to h-12 w-12 (48px, matching the mark logo) with UponAI Blue fill on
   the fallback + hover ring + subtle scale lift — user feedback that
   the previous h-9→h-11 bump didn't read as a visible change. Three
   layered brand-color accents in chrome per the RESTRAINT directive:
   --color-header hue shifted from 240 (neutral zinc) to 220 (gentle
   navy) with saturation bumped 10%→20%; 2px UponAI Blue strip at the
   top edge of the viewport; near-imperceptible top-down gradient on
   body background (2% lightness delta, background-attachment: fixed).
   Each accent whispers — a designer notices immediately; the user
   notices after looking for it. Calibration target: dial down if any
   element reads as obvious. Subtle-but-load-bearing additional change:
   AppShell wrapper's bg-background was removed so the body gradient
   shows through (without this the gradient would be invisible
   everywhere AppShell renders — pre-phase audit caught the latent bug
   before execution).

Phase 1.6b-ii-b — Auth-flow page migrations (Signup, Invite, NotFound) ✅
Final sub-phase of Phase 1.6b. Migrates the three remaining page
surfaces to shadcn primitives + the finalized theme from 1.6b-iii.
Pages were deferred to last so they'd inherit the new theme on first
migration without rework.

Delivered:

SignupPage — aggressive onboarding-flow refactor:
✅ Branded hero (full lockup logo at 80px, "Welcome to UponAI" heading,
   "You're joining {tenant_name}" personalization) matching
   AnonymousLanding's pre-app surface treatment
✅ Card-wrapped form with shadcn Input + Label + FieldHelp on the name
   field; password field with min-length hint preserved
✅ Inline SignupApiError class + extractDetail helper so FormError
   humanizes 4xx/5xx responses — eliminates the audience-reframe
   failure mode where errors rendered as raw
   "signup failed: ${status} ${text}" (banked finding from 1.6b-i's
   pre-phase audit)
✅ InvalidInvitationView refactored: shadcn Card (bg-card-muted) for
   the serious/in-state treatment, full lockup logo at 64px,
   humanized message for 404 vs other errors
✅ Loading state: branded Skeleton (logo + heading + tagline shape)
✅ Submit button label "Create my workspace" (audience-reframe action
   verb) with variant="contrast"
✅ Success redirect to /?signup=success preserved (HomePage's
   SignupSuccessBanner consumes the query param)

InvitePage — surgical migration:
✅ Heading + subtitle + Card with form pattern matching SettingsPage
✅ "Workspace name" label (audience-reframe from "Tenant name");
   id="tenant" preserved for any future test-stability needs;
   tenant_name stays in the API contract
✅ FieldHelp on both fields with concrete examples
✅ Inline InviteApiError + toInviteApiError helper parsing
   authedFetch's "${path} failed: ${status} ${text}" message back
   into structured (status, detail). JSON `detail` envelope unwrapped.
✅ Success state: shadcn Alert (success variant) + load-bearing URL
   copy widget preserved (admin needs the signup URL to send out-of-
   band; email delivery still out of scope). "Send another invite"
   affordance returns to the form with fields cleared.
✅ Submit button "Send invitation" + lucide Send icon, variant="contrast"

NotFoundPage:
✅ Extracted from inline JSX in App.tsx into
   apps/web/src/pages/NotFoundPage.tsx
✅ Polished treatment: mark logo at 48px, lucide FileQuestion at 64px
   (data-testid for the lucide-class-name-fragility discipline),
   "Page not found" heading, friendly subtitle ("moved or the link
   might be stale"), two CTAs (Go to dashboard primary,
   Go back outline using navigate(-1)), "Contact your administrator"
   helper line

Gradient sweep (chrome-accent visibility on every surface):
✅ AnonymousLanding's <main> wrapper: bg-background removed so the
   body gradient (from 1.6b-iii fix-up) shows through
✅ HomePage's auth-loading <main> wrapper: same fix
✅ RequireAuth + RequireAdmin loading-state <main> wrappers: same fix
✅ SignupPage and NotFoundPage own <main> wrappers also use just
   `text-foreground min-h-dvh` (no bg-background) so the gradient
   shows through
✅ Result: every visible surface in the app now inherits the chrome
   accents from 1.6b-iii (body gradient, top-edge brand strip is
   AppShell-only by design)

Tests: 174 → 193 frontend (+19 net new). All three page test files
are net-new additions (no prior tests existed for these pages).
SignupPage.test.tsx covers token-missing, 404, loading, success,
500 → humanized FormError, 422 → detail-passthrough, and successful-
submit-navigates-to-success. InvitePage.test.tsx covers form render,
POST body assembly, success-state URL widget, "Send another"
reset, and 500 → humanized FormError. NotFoundPage.test.tsx covers
heading, icon (via data-testid), copy, both CTAs.

Bundle delta: CSS -3.15 KB raw / -0.59 KB gz (better than predicted —
the dead emerald/red/zinc utility classes from the migrated pre-shadcn
pages were purged from the tree); JS +2.50 KB raw / +0.70 KB gz from
the new page components and inline error classes.

Banked findings:
- The "status-prefixed error.message" pattern flagged in 1.6b-i's
  audit (SignupPage specifically) is now eliminated across every
  form surface. Phase-wide audience-reframe principle holds.
- "URL copy widget is load-bearing" — original plan would have
  replaced it with a bare confirmation Alert. Pre-phase code-read
  caught the "email delivery out of scope" subtitle in the existing
  page, preserving real admin workflow utility. Banking the discipline:
  read the code BEFORE drafting; surface-level plans miss the actual
  user-facing affordances.
- "When a fix is one line and the bug is 'this would happen elsewhere
  too', fix the elsewhere too in the same commit." The gradient sweep
  (5 wrappers, 5 one-line edits) closes the chrome-accent visibility
  gap across all surfaces — separate-commit drift avoided.

Phase 1.6b is now fully delivered. Foundation (1.6b-i), tenant page
migrations + mappings refactor (1.6b-ii-a), theme depth refresh +
brand-presence fix-up (1.6b-iii), auth-flow page migrations (1.6b-ii-b).
Total: 38+ commits across the sub-phases. Phase 1.6 closes.


Deferred to later phases:
⏳ Mobile hamburger via Sheet primitive
⏳ Custom lightweight first-time tour
⏳ Iterate --color-card to hsl 240 5.9% 18% if 15% still reads flat
   in extended use
⏳ Email delivery for invitations (eliminates the URL-copy widget;
   admin sends invite, client receives email automatically)

Tech debt noted (HANDOFF.md):
- Logo PNG is actually JPEG-encoded with baked-in black background; works
  on dark mode only. Re-export with transparency before light mode is
  added.


Phase 1.7 — Admin Impersonation ✅

Lets an uponai_admin enter any active tenant's workspace via context-
switch and operate fully within that tenant's scoped context, with
every audit row preserving the real admin actor AND the impersonated
tenant. Promoted from Phase 6 deferred ("Admin impersonation (read-
only view of any tenant's workspace for support)") and broadened from
read-only to FULL OPERATIONAL — admin can do everything a tenant_user
can do in the impersonated scope (configure credentials, edit
mappings, capture preflights, run migrations).

✅ Phase 1.7.0 — pre-phase audit (no code; findings + version-lock).
   Confirmed: ContextVar seam, dual-actor audit columns already exist
   (no migration needed; structural marker is
   actor_role='uponai_admin' AND tenant_id IS NOT NULL); Version-1
   approach (server-side context switch with admin identity preserved
   in audit). Decision deliverable, not a commit.

✅ Phase 1.7.1 — backend (commit 845316f)
   - X-Acting-Tenant header honored by get_current_user; tenant_user
     sending it hard-403s ("privilege-escalation attempt"); target
     tenant must exist + not soft-deleted + status='active'.
   - require_role('tenant_user') widened to accept uponai_admin ONLY
     when impersonation context is active (today's safety default
     preserved otherwise).
   - audit.record() auto-stamps audit_metadata.impersonated_via_admin=
     true at the write seam — every audit row made while impersonating
     carries the marker, no caller can forget it.
   - GET /api/admin/tenants returns active+non-deleted tenants for
     the selector.
   - 16 tests including the load-bearing tenant_user-can't-impersonate
     negative test + the audit dual-actor + marker assertion.

✅ Phase 1.7.2 — frontend with 4-layer safety (commits 04da33a + 0e3020a)
   - Pure state module (impersonation.ts): sessionStorage + window.name
     intent-token + 2h TTL.
   - ImpersonationProvider + useImpersonation hook; first-write confirm
     dialog (non-dismissible, fires once per session).
   - Banner (non-dismissible amber/red stripe, can't be missed).
   - http.ts header injection + first-write gate at the request seam.
   - AdminTenantsPage selector + Enter buttons.
   - 27 tests: TTL/mismatch/duplicate-tab boundaries, banner rendering
     across 4 states, header injection + cancel-throws-412.
   The four cooperative safety layers (banner + intent token + TTL +
   first-write confirm) close the new-tab / session-restore / stale-
   context hole that sessionStorage alone leaves open.

✅ Phase 1.7.3 — closeout + isolation tests
   - 5 cross-tenant isolation tests pinning the load-bearing security
     claim: admin impersonating tenant A cannot reach tenant B's
     mappings (list or by id), credentials, or source-domain
     credential lookups; tenant switch flips the view cleanly per
     request. Any leak fails CI before reaching prod.
   - HANDOFF + ROADMAP doc promotion from Phase 6 deferred.

Operator usage: admin signs in, navigates to /admin/tenants, clicks
Enter on a tenant → banner appears → admin lands on the tenant's
source-domains page → first write triggers a one-time per-session
confirm → subsequent writes proceed silently. Exit clears the
context. Duplicate Tab and 2h-old sessions auto-tear-down with a
red banner directing re-entry.


Phase 1 SUMMARY — what you have when Phase 1 is complete
A working multi-tenant SaaS shell on AWS-ready architecture:

Admins invite clients by email
Clients sign up, land in isolated tenant workspaces
Clients save encrypted NetSapiens credentials and configure domain mappings
Everyone can log in, see their data, and not see anyone else's data
Admins can impersonate any active tenant to support/operate on their behalf
The product looks like an UponAI product

Nothing about migrations runs yet. That's Phase 2+.

Phase 2 — Preflight Engine (in progress)
Reads source-platform configuration into structured + raw form so the
destination-write side (Phase 3+) can replay it. Read-only against
NetSapiens; no writes go to NetSapiens in Phase 2.

Sub-phase tree (revised 2026-05-16 after Phase 2-iii reconnaissance
discovered the unified ``/users`` entity-table architecture, collapsing
the originally-separate Auto Attendant + Call Queue sub-phases into
Phase 2-iii unified User capture. Device capture moved to 2-iv):

Shipped:
✅ Phase 2-i:  Domain + Address capture (commits f294746 + 106e2e9,
              CI green, live-verified against claude.com.mv)
✅ Phase 2-ii: Phone Number + Time Frame + Time Range + Dial Rule
              capture (commit 1090b86, CI green, live-verified against
              claude.com.mv).
              KNOWN LATENT BUG: ``TimeRange`` Pydantic aliases
              (``time-begins``, ``time-ends``, ``date-begins``,
              ``date-ends``) do not match real API field names
              (``start-time``, ``end-time``, ``start-date``,
              ``end-date``). Structured columns NULL on real captures;
              ``raw_response`` JSONB captures correctly. Surfaced
              during 2-iii reconnaissance by sample-row inspection
              (rowcount-only verification missed it). Phase 2-ii.5
              corrects this.

Shipped (corrective sub-phase, addresses the 2-ii latent bug above):
✅ Phase 2-ii.5: TimeFrame schema correction — live-verified against
                 claude.com.mv on 2026-05-16 via direct service-call
                 invocation (HTTP auth temporarily broken in dev,
                 tracked separately). 337 backend tests passing.
   - Dropped ``preflight_time_range`` table (never held real data)
   - Added ``preflight_time_frame_days_of_week`` (28 day-time-pair +
     8 recurrence + expiry + observance columns)
   - Restructured ``preflight_time_frame`` to align with real
     list-endpoint shape (``timeframe_name`` / ``timeframe_type`` /
     ``timeframe_id`` / ``user`` / ``end_on``; dropped ``owner`` /
     ``order`` / ``description``)
   - Pydantic discriminated union ``TimeFrame = Annotated[
     TimeFrameAlways | TimeFrameDaysOfWeek, Discriminator(
     "timeframe_type")]``. Client uses ``TypeAdapter`` since a
     type alias has no ``.model_validate``.
   - Dropped the Phase 2-ii N+1 detail-fetch — real list responses
     are self-sufficient
   - Live verification result: 1 run / 1 domain / 1 address /
     3 time_frames (2 always + 1 days-of-week) / 1 days_of_week_entry
     (Business Hours: Mon 0800-1700 .. Fri 0800-1700, recurrence
     weekly) / 1 phone_number / 6 dial_rules, warnings=[]
   - Four new disciplines banked (HANDOFF.md, gitignored personal
     notes): entity-type discriminators, verification methodology
     (row count + sample-row column inspection), N+1 detail-fetch
     reversal, inconsistent casing on a single field

Shipped:
✅ Phase 2-iii: User capture (unified) — all ``service-code`` variants
              (commit a4d80bf, CI green, live-verified against
              claude.com.mv via HTTP + abcrefrigeration.com via direct
              service-call invocation surrogate on 2026-05-16).
              5 new tables (preflight_user, _user_answer_rule,
              _auto_attendant, _call_queue, _call_queue_agent);
              explicit classify_user dispatcher (5 variants);
              is_destination_writable Phase 3 hint column; 8 alignment
              warnings; bulk /agents endpoint per D3; per-user N+1
              detail fetch per D1 (compliance-load-bearing). Six new
              banked disciplines (HANDOFF.md).
              BREAKING: warnings JSON shape rotated to locked Phase 2-iii
              format (warning_code/severity/entity_type/entity_id/
              message/raw_response); 2-ii dial-rule warning migrated.
              API shape change: get_run_with_details returns
              PreflightRunCapture dataclass; answer_rules flat top-level.
              337 → 399 backend tests.

✅ Phase 2-iv: Device capture (phones + user_devices)
              (commits 72c454c..6a53ac5, live-verified against
              abcrefrigeration.com via run 0f38b293 on 2026-05-17).
              2 new tables (preflight_phone, preflight_user_device);
              24 SIP URI slots enumerated per phone (C1); 7-variant
              classify_endpoint_type taxonomy with explicit dispatcher
              (precedence: Acrobits → hardware vendor → iOS → Android
              → unknown); per-row shared-DEK envelope encrypting up
              to 2 fields per Discipline 13 (1 on phone,
              device_provisioning_password; 2 on user_device,
              device_provisioning_password +
              device_sip_registration_password). 6 alignment warnings:
              USER_DEVICE_REFERENCES_UNCAPTURED_PHONE,
              PHONE_HAS_NO_USER_DEVICE_BINDING,
              STALE_PHYSICAL_PHONE_GHOST_DETECTED,
              UNKNOWN_ENDPOINT_USER_AGENT,
              ACROBITS_DOMAIN_REQUIRES_PROVISIONING,
              USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS.
              Discipline 18 service-layer invariant: encrypted_dek
              non-NULL iff any *_present=true; enforced by
              encrypt_row_fields construction. 9 new banked
              disciplines (docs/HANDOFF.md): 11-19. 399 → 482
              backend tests.

Remaining capture sub-phases:
⏳ Phase 2-iv.1: Frontend null-filter pass for SIP URI slots
   (Section 5 R6). Phase 2-vi UI should suppress empty SIP URI slots
   2-24 by default. Phase 3 requires the slot-number-to-content
   mapping preserved exactly, but UI rendering should filter null
   slots before display.
✅ Phase 2-iv.2: Address scope reference normalization — COMPLETE.
   Architecture Option γ: canonical preflight_address + new
   preflight_address_reference table holding N derived rows per
   address — one per reference scope. 5 scopes locked: domain, user,
   device, caller_id, orphan. preflight_address.scope is now NULL for
   new captures; authoritative scope lives on the reference rows (D2
   + D7). Capture chain swaps to /addresses?show_all_personal=yes to
   surface user-scope + device-scope + caller_id_endpoint records
   alongside the bare domain default. Compound CHECK enforces D4
   row-shape contract; NULLS NOT DISTINCT unique index per (run,
   source, scope, user_ext, device_id) prevents duplicate emissions.
   2 new warning codes: ADDRESS_REFERENCED_BUT_UNCAPTURED (warning)
   + DUPLICATE_ADDRESS_RECORDED (info severity via new _emit_warning
   kwarg). D9 coexistence preserved: legacy
   USER_DEVICE_E911_REFERENCES_UNCAPTURED_ADDRESS still fires from
   Phase 2-iv position. New banked Discipline 21: case-sensitive
   exact-match sentinel detection (`*`, `Default`, `address_endpoint`).
   Step 10 algorithm fix: domain-scope detection uses user='*'
   sentinel per D10 rather than is_domain_default (Viirtue ships
   is_domain_default=False inconsistently). Step 11 cross-domain
   probe against claude.com.mv surfaced a real wire-shape variation
   (claude.com.mv domain-default record carries the extra
   'domain_default' field; abc's does not) — informational only, the
   D10 sentinel-based algorithm routes around the variation
   correctly. Live-verified against abcrefrigeration.com (Step 10
   run b6c2d37a) and claude.com.mv (Step 11 probe). 543 backend tests
   passing (482 baseline + 50 Phase 2-iv.2 + 11 token manager
   refresh-grant + 1 auth endpoint contract test).
✅ Phase 2-iv.3: Unknown_endpoint UA investigation — closed no-change.
   Investigation against run 0f38b293 found 2 records with empty
   user-agent strings (user 4000, devices '4000' and '4000a'), residue
   of expired anomalous registrations. Existing
   classify_endpoint_type=unknown_endpoint behavior is correct. Phase 3
   is_destination_writable=False handles them appropriately.
   UNKNOWN_ENDPOINT_USER_AGENT warning fires correctly for operator
   awareness. No code change needed. See docs/HANDOFF.md for the banked
   pattern.
⏳ Phase 2-iv.4: Address-endpoint capture (user-to-address bindings)
   — separate entity from preflight_address. Requires a new
   preflight_address_endpoint table + a separate Pydantic model.
   Live finding from 2-i: the bare /domains/{domain}/addresses
   endpoint returns address records only; adding show_all_personal=yes
   (spec gotcha #9) returns a mixed set of addresses + address-
   endpoint bindings that silently coerce via the Address model's
   extra="allow" → corrupt rows. MUST add the binding table +
   a pre-validation router (entity-type routing before Pydantic)
   BEFORE re-enabling the flag. Phase 2-iii surfaced that the
   per-user emergency-address-id is directly on the user record, so
   urgency is reduced — defer further until Phase 3 reveals its
   actual write-side need.
✅ Phase 2-iii.5: Auto-attendant recursive menu-tree capture —
   COMPLETE (shipped 2026-05-19). Recursive walk via the
   `/domains/{d}/users/{user}/autoattendants/{prompt}` endpoint
   (NOT the discovery record's `read_path`, which is a Viirtue red
   herring per probe Q4). 10 atomic commits on plan-2iii5
   (a4c5f37 → bd502a0) + docs commit. New table
   `preflight_auto_attendant_menu_node` (30 cols, self-FK CASCADE
   for tree linkage) + migration 016. `_fetch_auto_attendant_tree`
   algorithm with per-AA atomicity (HIGH #4 HARD STOP on
   transport/5xx/timeout via `_AATreeFetchFailed`), per-AA cycle
   detection (LOW #12), depth-cap=10, run-level cross-AA dedup
   (Step 7 finding — D2 cycle scope ≠ D7 unique-constraint scope).
   7 new warning codes: AA_MENU_TREE_FETCH_FAILED,
   AA_MENU_NODE_NOT_FOUND, AA_MENU_NODE_CYCLE_DETECTED,
   AA_MENU_TREE_DEPTH_LIMIT_REACHED, AA_MISSING_STARTING_PROMPT,
   AA_MENU_NODE_REFERENCES_UNCAPTURED_USER,
   AA_OPTION_UNKNOWN_DESTINATION (info severity per R2-L3).
   PreflightAutoAttendantMenuNodeSchema with 25 exposed fields
   (5 omitted: tenant_id + run_id + domain_id + raw_response +
   captured_at). 597 backend tests passing (543 baseline + 54
   new across 9 categories A–I). Live-verified abc Step 10
   (run 920ae737 — 1 menu node at depth=0, identity + audio +
   flags + options all match Q2 fixture verbatim). Cross-domain
   HARD STOP gate Step 11 trivially passed (claude.com.mv has
   zero AAs configured). Banked findings in HANDOFF.md: Alembic
   32-char revision_id, Pydantic v2 child-first validator MRO,
   SQLAlchemy 2.0 default=callable timing, D2-vs-D7 scope
   finding + run-level dedup fix, live-verification commit
   requirement, multi-tier recursion coverage gap pending first
   complex-AA customer migration.


✅ **Phase 2-v: Async job runner (Celery)** — SHIPPED IN-TREE
   (prod smoke checklist in HANDOFF.md "Phase 2-v prod-smoke checklist")

   All 14 steps shipped:

   - Steps 1-5 (commit f3339b6): migration 017 (`celery_task_id`
     column), `app/celery_app.py` with explicit task discovery + result
     backend (ignore_result=True), `app/tasks/preflight.py` with
     `_run_preflight` async body, conftest eager-mode autouse fixture,
     18 tests.
   - Steps 6-7 (commit 6f15284): `create_pending_run()` service helper,
     POST /api/preflight-runs returns **202 Accepted** with
     `{run_id, status:'pending'}`, calls `start_preflight_task.delay()`
     wrapped in try/except so broker errors never surface as 5xx.
   - Steps 9-11 (commit 601b411): `celery-worker` service in
     `docker-compose.yml`, `just worker` + `just worker-d`, Cat D
     endpoint tests.
   - Steps 12-14 (commit 9b609ae): outbound token-bucket rate limiter
     in `app/engine/netsapiens/rate_limiter.py` (Lua-atomic
     refill+acquire, per-host keys, 5 rps / 10 burst defaults,
     configurable via `platform_credentials.rate_limit_rps` /
     `rate_limit_burst`), wired into `NetSapiensClient._request_json`
     as the first await in the request path, 19 tests.

   "Shipped in-tree" means the code, tests, and CD all reflect the
   async path. End-to-end prod verification is the operator-driven
   smoke checklist in HANDOFF (the celery-worker container restarts on
   every CD run; the smoke is one preflight kicked off via the portal
   to confirm pending → running → completed lands in the worker, not
   in the API process).

   Cumulative HTTP cost per domain after Phase 2-iv (Discipline 16):

   ```
   2·u_standard + U + Q + 5
   ```

   | Variable       | Meaning                    |
   |----------------|----------------------------|
   | `U`            | Total users                |
   | `u_standard`   | Standard-variant users     |
   | `Q`            | Call queues                |

   Example: 500 users, 50 call queues, 450 standard users → **~1,455 HTTP
   calls per preflight run.** With the 5 rps default, that's ~5 minutes
   of pure-network time per domain at the rate-limiter floor — the
   Celery worker carries it without blocking an API process.


✅ **Phase 2-vi: Frontend integration** — SHIPPED (core flow)

   - 2-vi.1 (commit 780a742): GET /api/source-domains backend.
   - 2-vi.2 (commit 98ab4c2): SourceDomainsPage picker + client filter
     at 602-domain scale.
   - 2-vi.2b + 2-vi.3 (commit 8758d48): default-mapping rule (per-source-
     credential) + capture-mapping endpoint (idempotent on
     `(tenant, source_domain)`, materializes a `domain_mappings` row
     from the default) + per-row Capture button with preflight polling
     + inline entity-count + warning summary.
   - 2-vi.2b heal (commit fff4306): heals legacy mappings with
     `source_credential_id=NULL` on first Capture click.

   Follow-on threads (not yet shipped, currently no consumer):

   - Preflight run history page (`/preflight-runs` list).
   - Preflight run detail page (`/preflight-runs/:id` full entity
     breakdown, all warnings, raw response inspection).


⏳ **Phase 2-vii: NMS Dial Translation special filtering**

   If needed beyond what `/dialrules` capture already provides.






Phase 2-i delivered (commits f294746 + 106e2e9 — CI green):
- app/engine/netsapiens/ module: NetSapiensClient (read-only), OAuth2
  token exchange with Redis caching (TTL=3500s, 100s buffer below
  NetSapiens' 3600s), typed exception hierarchy (NetSapiensAuthError,
  NetSapiensNotFound, NetSapiensRateLimit, NetSapiensServerError,
  NetSapiensTimeout, NetSapiensInvalidResponse), Pydantic Domain +
  Address models with kebab-case → snake_case alias mapping +
  raw catch-all field for audit / recovery
- app/cache.py: shared async Redis singleton (will be reused by 2-v Celery)
- Alembic migration 010: preflight_runs, preflight_domain,
  preflight_address tables + ALTER domain_mappings to add
  source_credential_id + destination_credential_id FK columns
- app/services/preflight.py: synchronous orchestration of domain +
  address capture; tenant-scoped via current_tenant_id_var
- POST /api/preflight-runs + GET /api/preflight-runs/{id}; humanized
  error mapping (502/504/429/404/400) for upstream failures
- 39 new backend tests; 228 → 267 backend total

Architectural decisions (banked):
- Capture pattern: every entity table has typed columns for fields we
  query plus a raw_response JSONB column with the full unmodified API
  response. Add structured columns as needs surface; never lose data.
- Field naming: kebab-case in NetSapiens JSON, snake_case in Python
  and Postgres. Translation lives at the Pydantic layer via
  Field(alias=...).
- One client class reused across all sub-phases. Phase 2-ii/iii/iv
  add capture methods to the existing NetSapiensClient rather than
  introducing entity-specific clients.
- Errors normalized at the client boundary; raw urllib/httpx errors
  never leak to callers.
- Sync first (2-i); async via Celery in 2-v when real-data volumes need it.
- DomainMapping → PlatformCredential FK was missing from Phase 1.5's
  schema; migration 010 added source_credential_id +
  destination_credential_id as nullable columns. Pre-Phase-2-vi frontend
  doesn't yet expose a UI to set these — smoke testing requires manual
  SQL until 2-vi ships. Banking the manual-SQL expectation explicitly.
- Probe (app/services/netsapiens_probe.py) and Client coexist with
  overlapping OAuth2 logic. Probe = "does this work?", Client = "fetch
  data" — different responsibilities. Revisit dedup if a third
  NetSapiens-auth path emerges (likely in Phase 3 destination-write
  layer).
- Body-shape validation on 2xx responses: a 200 from a parked-domain
  holding page (text/html) is rejected as NetSapiensInvalidResponse,
  not silently mis-parsed. Mirrors the discipline from Phase 1.5
  probe's parked-domain bug fix.

Phase 2-ii delivered (commit 1090b86 — CI run 25959740641, green; live-verified end-to-end against Viirtue claude.com.mv on 2026-05-16: 1 run / 1 domain / 1 address / 3 time_frames / 7 time_ranges / 1 phone_number / 6 dial_rules, warnings=[], status=completed):
- Alembic migration 011 (``011_preflight_routing``): four new capture
  tables (``preflight_time_frame``, ``preflight_time_range``,
  ``preflight_phone_number``, ``preflight_dial_rule``) + ``warnings``
  JSONB column on ``preflight_runs``. Unique constraint on
  (preflight_run_id, source_dialrule_id) so re-capture in one run is a
  programming error, not a normal case.
- Pydantic models: ``PhoneNumber``, ``TimeFrame`` (with nested
  ``time_range_data: list[TimeRange]``), ``TimeRange`` (polymorphic
  day-of-week-number: ``str | int``), ``DialRule`` (21 fields including
  the base64 ``dialrule`` identifier).
- NetSapiensClient: ``list_phone_numbers``, ``get_phone_number``,
  ``list_time_frames``, ``get_time_frame``, ``list_dial_rules``. Dial
  rules live under ``/domains/{d}/dialplans/{d}/dialrules`` — the path
  embeds the domain twice and the URL-contract test pins it.
- Service: capture chain extends Domain → Address →
  TimeFrame(+TimeRange) → PhoneNumber → DialRule. Strict
  ``_extract_did_from_match_to_uri`` regex (``^\d{10,15}_``) drives the
  one and only alignment-warning case shipped in 2-ii: "dial rule
  references a DID that wasn't captured as a phonenumber." Strict on
  purpose — a loose helper would fire on every platform-default rule
  (``*``, ``Emerg*``, ``sip:911@*``) and bury real anomalies under noise.
- Router: ``PreflightRunDetail`` carries ``warnings: list[dict]`` and
  nested ``time_frames`` (with embedded ``time_ranges``),
  ``phone_numbers``, ``dial_rules``. ``error_message`` keeps its 2-i
  semantics (fatal failures only); ``warnings`` is the non-fatal channel.
- 65 new backend tests across initial 2-ii ship + two live-verification
  fix-ups (see below). 267 → 332 backend total. Covers URL contracts,
  envelope shapes, pagination, strict DID-helper rejection cases,
  end-to-end persistence for each entity, alignment-warning fire-only-once
  contract, list/detail shape acceptance, and paired int+str
  polymorphic-field coverage.
- Deleted Phase 2-iv stub: ``NetSapiensClient.list_users`` is removed
  entirely. 2-iv will reintroduce it with a real implementation when
  the entity-type router for ``show_all_personal=yes`` lands.

Phase 2-ii live-verification fix-ups (shipped in the same commit
1090b86 — surfaced by sequential round-trips against Viirtue):
- TimeFrame list-vs-detail shape divergence resolved. The list endpoint
  returns records keyed ``timeframe-name`` with no nested ranges; the
  detail endpoint returns the same entity keyed ``time-frame`` with
  ``time-range-data`` attached. ``TimeFrame`` Pydantic model uses
  ``AliasChoices("time-frame", "timeframe-name")`` to accept both;
  service layer issues N+1 ``get_time_frame`` per list record to
  populate nested ranges. Banked as a parallel discipline to the
  URL-contract discipline (see HANDOFF.md "List-endpoint and
  detail-endpoint shapes diverge").
- DialRule + PhoneNumber polymorphic-string fields resolved. 9
  DialRule and 3 PhoneNumber user-input fields now declare
  ``str | int | None``; service layer coerces to str at write via a
  shared module-level ``_stringify`` helper.
  ``_extract_did_from_match_to_uri`` widened to accept int safely
  (returns None on pure-int input, preserving strict-helper contract).
  Banked as a discipline parallel to URL-contract and list/detail-shape
  (see HANDOFF.md "Polymorphic user-input fields").

Deferred to later Phase 2 sub-phases:
⏳ Address-endpoint binding path (Phase 2 emergency-address-endpoint
   work — endpoint path TBD).
⏳ Device capture path (probe returned 404 on
   /domains/{domain}/devices; resolved during 2-iii implementation by
   populating the test domain with a real device).

Architectural findings banked during 2-iii reconnaissance (2026-05-16):
These shaped the revised sub-phase tree above; full detail in
``docs/HANDOFF.md``.

1. ``/domains/{d}/users`` is the master entity table for all
   user-shaped objects. ``service-code`` is the entity-type
   discriminator. Collapses former 2-iv (AA) and 2-v (Queue) into
   2-iv (unified User capture).

2. NetSapiens entities may have multi-shape schemas distinguished by
   a ``*-type`` field. TimeFrame is the first case (``timeframe-type``
   = ``always`` vs ``days-of-week``). Bank as a fourth parallel
   discipline alongside URL-contract, list/detail-divergence, and
   polymorphic-fields.

3. Phase 2-i and 2-ii code paths work correctly on legacy non-postfix
   domains EXCEPT for TimeFrame capture (fixed in 2-ii.5).

4. Verification methodology extension: "DB row count" is insufficient.
   Live verification must include sample-row column inspection.
   The 2-ii ship on 1090b86 reported 7 time_range rows but didn't
   check that the structured columns were NULL — bug only surfaced
   when 2-iii reconnaissance opened the rows.

5. Phase 3 (writes) design questions banked:
   - Multiple dial plans per domain (no ``/dialplans`` list endpoint
     exists)
   - service-code dispatch on write: system-tod users skip; system-aa
     POSTs to ``/attendants``; system-queue POSTs to ``/callqueues``
   - Parks vs Queues secondary discriminator

Legacy Phase 2 spec (pre-decomposition into sub-phases):
The migration engine starts existing. Pre-flight is read-only — validates everything before a real migration can be attempted.
Deliverables:

Migration engine skeleton: a Python module independent of the web app
httpx-based NetSapiens API client with rate limiting (5 req/s default per destination host)
Pre-flight checks: API key validity, source domain readability, destination capacity, entity counts, blocker detection
Background job execution via Celery (pre-flight runs asynchronously)
POST /api/migrations to start a pre-flight, GET /api/migrations/{id} to poll status
React UI: select domain, run pre-flight, see green/yellow/red findings dashboard
4 more database tables enabled: migrations, migration_jobs, preflight_results, plus migration-status enums

Sub-steps:

⏳ Add Celery worker service to Docker Compose
⏳ Wire Celery app config, broker (Redis), result backend
⏳ Build migration engine skeleton (app/engine/) — separable from web app, importable standalone
⏳ Implement NetSapiens HTTP client with token bucket rate limiter (per-host bucketing, 5 req/s default)
⏳ Implement per-entity-type readers (source side): users, devices, DIDs, answer rules, time frames, auto attendants, call queues, contacts, blocked numbers
⏳ Implement pre-flight check logic for each entity type
⏳ Implement Alembic revision adding migration-related tables
⏳ Build /api/migrations endpoints (create, get, list)
⏳ Build React UI for kicking off pre-flight and viewing results
⏳ Tests covering rate limiter, readers (with mocked NetSapiens responses), pre-flight check logic
⏳ Manual test: configure a real NetSapiens source, run pre-flight, see real counts


Phase 3-MVP — NetSapiens v2 Domain Migration ✅
Single-domain end-to-end migration writer (Viirtue → Atlantech,
NetSapiens v2 → NetSapiens v2). Live-verified:
abcrefrigeration.com → abcrefrigeration.com.myvoip — 27.2s, 0
failures, migration_run beee0b34-a5cf-4e5e-b267-4bf26cac5b1b.

Steps 1-9: migration 018 + MigrationRun / MigrationIdMapping ORMs +
topological orchestrator + 12 entity writers (all 14 WRITE_ORDER
positions; aa_menu_node + audio_prompt absorbed into the AA writer)
+ D8 validation report + migrate_domain.py CLI. Suite 623 → 644.

The MVP took a real-write path (read-first idempotency, fail-fast,
captured-preflight source data) rather than the originally-planned
dry-run-first engine described below — the dry-run plan is
superseded. See HANDOFF.md "Phase 3-MVP" for the locked decisions
D1-D12, the NetSapiens v2 empirical findings, and deferred gaps.

Next:
  - 50 Tel migration (Viirtue → Atlantech, ~3000 users, ~500 queues)
  - Device + answer_rule PATCH gaps (write-fidelity follow-ups)
  - Admin endpoint for domain_mappings credential linking
  - Phase 2-v resume (async preflight for scale)


Phase 3 — Dry-Run Engine ⏳ (SUPERSEDED by Phase 3-MVP above)
Pre-flight passed. Now we simulate the full migration without writing anything to the destination.
Deliverables:

Full migration logic running, but destination writes are intercepted and recorded instead of sent
Per-entity transform layer: applies domain rename, postscript override, password reset to tenant-configured default (no force-change), SIP credential preservation, MAC sync-but-no-provisioning
Address validation flow via NetSapiens validate endpoint (pidflo-normalized payload)
Conflict detection (e.g., destination user extension already exists)
Stored dry-run report in S3 (JSON; optional PDF later)
React UI: dry-run progress, conflicts review, side-by-side diff, approve-or-abort gate

Sub-steps:

⏳ Implement transform layer for each entity type
⏳ Implement address validation flow (validate → use pidflo response in create)
⏳ Implement dry-run "fake HTTP client" that records intent without sending
⏳ Implement conflict detection (does this entity already exist on destination?)
⏳ Add dryrun_reports table; store summary in DB, full report in S3
⏳ Build React UI for dry-run kickoff + report viewing + approval
⏳ Tests covering transforms, conflict detection, dry-run report generation
⏳ Manual test: dry-run a real source domain, review the would-do report


Phase 4 — Commit Engine ⏳
Real migration. Writes to the destination NetSapiens platform. Idempotent, resumable, audit-tracked.
Deliverables:

Same transform layer as dry-run, now writing for real
Entity-by-entity checkpointing in entity_checkpoints table
Resume-from-checkpoint on retry (no double-creates)
Live progress events streamed to UI (initially via polling, WebSocket in Phase 5)
Confirmation modal requiring typing the destination domain name
Pause/resume/abort controls
Final report: counts, duration, warnings, downloadable summary

Sub-steps:

⏳ Implement real destination writes per entity type
⏳ Implement checkpoint table writes after each successful entity
⏳ Implement resume logic: on job restart, read checkpoints, skip already-created entities
⏳ Wire progress events through Redis pub/sub
⏳ Build commit UI: confirmation, live progress, pause/abort
⏳ Build per-domain summary report view
⏳ Tests covering checkpoint resume, idempotency, partial-failure recovery
⏳ Manual test: migrate a real test domain end-to-end, verify phones re-register on destination, verify users can log in with Welcome1 and are forced to change password


Phase 5 — Bulk Mode + Polish ⏳
Single-domain commits work. Now layer in multi-domain, notifications, reporting, real email.
Deliverables:

Bulk mode: select multiple domains, run pre-flight / dry-run / commit across all
Sequential by default; configurable concurrency (default 2)
Failure isolation: one domain failing pauses that domain only, not the others
In-app notifications via WebSocket (replaces polling)
Real email via SES (replaces dev-log-only invite emails)
Downloadable PDF reports (replaces JSON-only)
Webhook receivers for NetSapiens audit log change detection
AWS production deployment story (Terraform)

Sub-steps:

⏳ Implement bulk migration coordinator (queue, per-domain workers, status grid)
⏳ Wire WebSocket endpoint for live event streaming
⏳ Replace in-app polling with WebSocket subscriptions in React
⏳ Integrate AWS SES; replace mock email with real send
⏳ Generate PDF reports (reportlab or similar) and store in S3
⏳ Build webhook receiver endpoint for NetSapiens audit log (HMAC validation, idempotency)
⏳ Define webhook_subscriptions table in DATA_MODEL.md § 2.x and add Alembic migration (subscription_id, tenant_id, host, expires_at, hmac_secret_encrypted, status, created_at, updated_at) — see ARCHITECTURE.md § 12.1
⏳ Write Terraform modules: VPC, ECS Fargate, RDS, ElastiCache, S3, KMS, ACM, CloudFront, ALB, Route 53
⏳ CI/CD pipeline: GitHub Actions deploys to staging on merge, manual promote to prod
⏳ Manual production deploy of staging environment, smoke test
⏳ Manual end-to-end: bulk migration of multiple domains, with real email notifications
✅ Phase 5.x: LocalStack KMS state persistence — resolved via
   DEV_KMS_BYPASS + reseed recipe (2026-05-18).
   Empirical investigation found that LocalStack Community Edition
   4.x does NOT persist KMS state regardless of PERSISTENCE/volume
   config — the originally-proposed docker-compose.yml fix would not
   have worked. Resolved with a different approach: added
   DEV_KMS_BYPASS + DEV_KMS_FIXED_KEY settings; encryption helpers
   branch on these and wrap/unwrap the per-row DEK with a fixed
   AES-256 key instead of calling KMS. Encrypted blobs survive
   restarts in dev. Production code path unchanged (real AWS KMS).
   `just reseed-credential <uuid>` recovers existing credentials
   from plaintext via stdin. See docs/HANDOFF.md Discipline 20.


Phase 6+ — Future Items ❄️
Deferred indefinitely. Not in current scope but tracked here so they don't get forgotten.

❄️ Stripe billing integration (subscriptions, invoices, usage tiers)
❄️ Multi-user-per-tenant (clients invite their own teammates)
❄️ Programmatic API for tenants (machine-to-machine, OAuth tokens)
❄️ Migration scheduling (off-hours runs)
❄️ Voicemail media file migration
❄️ Call detail records (CDR) migration
❄️ White-label option for resellers
✅ Admin impersonation — PROMOTED out of deferred-future; SHIPPED as
   Phase 1.7 (see Phase 1.7 section). Broadened from the original
   read-only scope to FULL OPERATIONAL: admin enters any active tenant
   via X-Acting-Tenant header, operates within their scoped context,
   audit records both the real admin actor and the impersonated tenant.
❄️ HIPAA BAA / SOC 2 certification path
❄️ Postgres row-level security (RLS) as defense-in-depth over application-layer scoping


Cross-cutting concerns
These live in every phase, not just one. Track them as background discipline.
Security

All credentials encrypted at rest (KMS envelope, Phase 1.4+)
All JWT validation server-side (Phase 1.2 ✅)
Audit log immutable at DB level (Phase 1.1 ✅)
Tenant isolation enforced at SQLAlchemy session layer (Phase 1.1 ✅)
No secrets in code or env files committed to git
Pre-commit hooks block accidental large file commits

Operational Discipline

Pre-commit + CI must pass before any merge
Every phase ends with just test + just lint green
Every phase ends with a commit + push (single commit per phase, ideally)
Every phase begins by reading the relevant spec docs (no drift from spec)
Developer review at phase boundaries

- ⚠ Pre-phase convention audit. Before drafting any new phase's
  plan-mode prompt, identify the 3-5 conventions the phase will rely
  on (route prefix shape, audit event shape, error handling shape,
  service-layer return contract, etc.) and verify each against the
  actual existing code, not the plan's assumed pattern. If conventions
  are inconsistent, the plan must propose normalizing them first or
  explicitly choose one and flag the inconsistencies as tech debt.
  Catches the "claimed but unverified" discipline gap that surfaced
  4 times in Phase 1: CI not running for 14 commits, API routes not
  loaded in browser for 5 sub-phases, router prefix convention
  inconsistent across 7 routers (the /api proxy bug), probe-test
  mocks matching the wrong response shape (the parked-domain probe
  bug). The fix takes 5-10 minutes per phase and would have caught
  each of these earlier.

- ⚠ Manual smoke test every phase before commit. Boot just dev, sign
  in as a tenant_user (and admin where relevant), exercise every new
  screen end-to-end in a browser. Automated tests use FastAPI's test
  client directly and bypass Vite's dev proxy; CI doesn't exercise
  the browser stack. Phase 1.5 closed with a latent /api-prefix
  proxy bug that had existed since Phase 1 scaffold — automated tests
  passed throughout because no test ever loaded a page in a browser.
  The smoke test is the only verification for the Vite dev proxy,
  for visual rendering, for UX cohesion, and for "does this actually
  feel right." 30-45 minutes per phase. Phase 1's closeout smoke test
  surfaced two functional correctness bugs (Vite /api proxy strip,
  parked-domain probe accepting 2xx as valid; fixed in 345f443 and
  fc6d3f4) plus ~10 UX issues for Phase 1.6 scope.

Rate Limiting (added per developer review)

Inbound API rate limiting via slowapi middleware (Phase 2+)
Outbound NetSapiens API rate limiting: 5 req/s default per destination host, configurable (Phase 2+)
Token-bucket implementation with backoff on observed latency or error-rate spikes
Configuration stored per credential row; enforcement keys on host derived from base_url

Observability

structlog JSON logs in production (Phase 1 ✅)
CloudWatch Logs + Metrics + Alarms (Phase 5)
Sentry for application errors (Phase 5)
AWS X-Ray for distributed tracing (Phase 5)

Testing Discipline

Minimum: test the failure paths, not just the happy paths
Auth tests use locally-minted RSA keypair, never hit Auth0 (Phase 1.2 ✅)
Management API tests monkeypatch helpers at the importing module (Phase 1.3 ✅)
NetSapiens API tests mock httpx (Phase 2+)
Integration tests against ephemeral Postgres per test via savepoints

Backend Patterns

- ⚠ SQLAlchemy autoflush ordering. Any SELECT against a session with
  pending changes triggers an implicit flush first. Service-layer
  pre-checks (uniqueness, capacity, conflict detection) must run BEFORE
  setattr() on loaded rows, against staged-but-not-applied values pulled
  from the update dict. Phase 1.5 surfaced this in domain_mappings
  update_mapping; the fix is the three-phase ordering: (1) field-name +
  null validation, (2) uniqueness pre-check against staged new value,
  (3) setattr + invariant enforcement + flush.

Known Issues / Tech Debt

✅ Phase 1.1 migration `002_credentials_and_mappings` passed an already-`ck_`-prefixed name to `sa.CheckConstraint`, which the SQLAlchemy naming convention (`ck_%(table_name)s_%(constraint_name)s` in `app/db/base.py`) double-prefixed, truncated to Postgres's 63-char identifier limit, and hashed — so `ck_domain_mappings_postscript_override_requires_destination` was stored as `ck_domain_mappings_ck_domain_mappings_postscript_overri_a09d`. Resolved by migration `008_fix_domain_constraint_name` which renames the stored constraint to the clean form (reversible). Phase 1.4a migration 006 avoided the same bug by passing suffix-only names; Phase 1.4d migration 007 followed the same convention.

- ✅ Alembic revision_id length limited to 32 chars by default
    alembic_version.version_num VARCHAR(32). Migration 008 hit this with
    the original 39-char name; renamed to fit. Resolved by:
    (1) migration 009 bumps column to VARCHAR(64), and
    (2) pre-commit hook (alembic-revision-id-length in
    .pre-commit-config.yaml, backed by apps/api/scripts/check_revision_ids.py)
    rejects revision_ids > 32 chars before commit. The bumped column is
    the safety net; the 32-char limit is the practical target.


How to read this doc

Find your current phase. Check what's done, what's next.
Each phase ends with a commit + manual verification step. Don't skip.
Sub-steps within a phase are in order of execution.
Anything marked ❄️ is intentionally deferred — flag it if you find yourself wanting to do it early; the answer is almost always "later."


Document maintenance
Update this doc:

When a phase completes (mark sub-steps ✅, fill in commit SHA)
When scope shifts within a phase (revise sub-steps)
When a new ❄️ item gets promoted into a real phase (move from "Future" to a numbered phase)
When a phase's developer review surfaces architectural changes (note them as cross-cutting concerns)

Source of truth for any conflict: the four spec docs (PRODUCT_SPEC.md, ARCHITECTURE.md, DATA_MODEL.md, NETSAPIENS_API_SPEC.md). This roadmap is a map; the specs are the territory.
