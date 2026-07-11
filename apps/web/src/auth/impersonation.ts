/**
 * Phase 1.7.2 — Admin impersonation client state.
 *
 * Pure (non-React) module that owns the layered safety scheme guarding
 * the X-Acting-Tenant signal. Four layers cooperate (the React provider
 * wires them into UI):
 *
 *  1. Persistent banner    (rendered by ImpersonationBanner)
 *  2. Intent-token         (here) — `window.name` carries a UUID that
 *                          survives same-tab reload but NOT Duplicate Tab
 *                          or session-restore. sessionStorage carries the
 *                          same token; mismatch ⇒ the context didn't come
 *                          from THIS tab's deliberate Enter click ⇒ tear
 *                          down and force re-entry.
 *  3. TTL (2 hours)        (here) — entry timestamp; aged-out contexts
 *                          tear down and prompt for re-entry. NOTE: TTL
 *                          teardown is a CLIENT-ONLY gate on issuing new
 *                          actions. Backend Celery jobs already running
 *                          continue independently (tenant_id is in their
 *                          task args, not in client state).
 *  4. First-write confirm  (here exposes confirmed flag; React provider
 *                          owns the dialog) — first POST/PATCH/DELETE
 *                          while impersonating prompts once per session.
 *
 * Storage layout:
 *   sessionStorage.acting_tenant_id          — UUID of impersonated tenant
 *   sessionStorage.acting_tenant_name        — display string (avoid extra fetch)
 *   sessionStorage.acting_tenant_slug        — display string
 *   sessionStorage.acting_tenant_entered_at  — ISO timestamp (TTL anchor)
 *   sessionStorage.acting_tenant_intent_token — UUID minted at Enter
 *   sessionStorage.acting_tenant_confirmed   — '1' iff first-write gate cleared
 *   window.name                              — same UUID as intent_token, OR ''
 *
 * The window.name trick is the load-bearing safety property: duplicating
 * a tab in Chrome copies sessionStorage but NOT window.name, so a
 * duplicated tab will see sessionStorage but find a mismatched window.name
 * and tear down. Same for browser session-restore (sessionStorage is
 * rehydrated; window.name typically lost).
 */

const KEY_TENANT_ID = 'acting_tenant_id';
const KEY_TENANT_NAME = 'acting_tenant_name';
const KEY_TENANT_SLUG = 'acting_tenant_slug';
const KEY_ENTERED_AT = 'acting_tenant_entered_at';
const KEY_INTENT_TOKEN = 'acting_tenant_intent_token';
const KEY_CONFIRMED = 'acting_tenant_confirmed';

// 2 hours — long enough that a multi-step migration (preflight + dry-run +
// commit can easily span 30–60 min on a real customer) doesn't keep
// kicking the operator out, short enough that "left the tab open
// overnight, came back not remembering why" forces a re-confirm.
const TTL_MS = 2 * 60 * 60 * 1000;

export interface ImpersonationContext {
  tenantId: string;
  tenantName: string;
  tenantSlug: string;
  enteredAt: string; // ISO
  confirmed: boolean;
}

export type ImpersonationStatus =
  | { kind: 'inactive' }
  | { kind: 'active'; ctx: ImpersonationContext }
  | { kind: 'expired'; previous: { tenantId: string; tenantName: string } }
  | { kind: 'mismatched'; previous: { tenantId: string; tenantName: string } };

function newToken(): string {
  // crypto.randomUUID is on every browser that ships Vite-targeted JS.
  // Fallback for absurd environments only.
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  // Last-resort pseudo-UUID; not security-critical (just needs to be
  // unguessable per-tab so duplicate-tabs reliably mismatch).
  return `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

function ssGet(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    // Private mode or storage-disabled environments. Treat as no value.
    return null;
  }
}

function ssSet(key: string, value: string): void {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    /* see ssGet */
  }
}

function ssRemove(key: string): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* see ssGet */
  }
}

function getWindowName(): string {
  try {
    return window.name ?? '';
  } catch {
    return '';
  }
}

function setWindowName(value: string): void {
  try {
    window.name = value;
  } catch {
    /* same as storage; degraded but safe */
  }
}

/**
 * Enter impersonation: writes all five sessionStorage keys + window.name.
 * Resets the confirmed flag — entering a new context (or re-entering)
 * MUST re-gate the first write, even if the operator was confirmed in
 * a previous session.
 */
export function enterImpersonation(tenantId: string, tenantName: string, tenantSlug: string): void {
  const token = newToken();
  ssSet(KEY_TENANT_ID, tenantId);
  ssSet(KEY_TENANT_NAME, tenantName);
  ssSet(KEY_TENANT_SLUG, tenantSlug);
  ssSet(KEY_ENTERED_AT, new Date().toISOString());
  ssSet(KEY_INTENT_TOKEN, token);
  ssSet(KEY_CONFIRMED, '0');
  setWindowName(token);
}

export function exitImpersonation(): void {
  ssRemove(KEY_TENANT_ID);
  ssRemove(KEY_TENANT_NAME);
  ssRemove(KEY_TENANT_SLUG);
  ssRemove(KEY_ENTERED_AT);
  ssRemove(KEY_INTENT_TOKEN);
  ssRemove(KEY_CONFIRMED);
  setWindowName('');
}

export function markConfirmed(): void {
  ssSet(KEY_CONFIRMED, '1');
}

/**
 * Resolve current state from storage, applying all four layered checks.
 *
 * Returns:
 *  - inactive: no impersonation context present
 *  - active: context valid and not expired
 *  - mismatched: sessionStorage has a context but window.name doesn't
 *    match — Duplicate Tab or session-restore. Storage is cleared as a
 *    side effect so a subsequent call returns 'inactive'.
 *  - expired: TTL exceeded. Storage is cleared.
 *
 * Reads only — no mutations except teardown on mismatch/expiry, which
 * is the intended behavior (stale context must not linger).
 */
export function loadImpersonation(): ImpersonationStatus {
  const tenantId = ssGet(KEY_TENANT_ID);
  if (!tenantId) return { kind: 'inactive' };

  const tenantName = ssGet(KEY_TENANT_NAME) ?? tenantId;
  const tenantSlug = ssGet(KEY_TENANT_SLUG) ?? '';
  const enteredAt = ssGet(KEY_ENTERED_AT);
  const storedToken = ssGet(KEY_INTENT_TOKEN);
  const winName = getWindowName();
  const confirmed = ssGet(KEY_CONFIRMED) === '1';
  const previous = { tenantId, tenantName };

  // Layer 2: token mismatch. Either window.name is empty (Duplicate Tab,
  // session-restore in browsers that wipe it) or it carries a different
  // token (extremely unlikely outside a programmatic mutation).
  if (!storedToken || !winName || storedToken !== winName) {
    exitImpersonation();
    return { kind: 'mismatched', previous };
  }

  // Layer 3: TTL. Missing timestamp is treated as expired (safer than
  // honoring an unknown-age context).
  if (!enteredAt) {
    exitImpersonation();
    return { kind: 'expired', previous };
  }
  const enteredMs = Date.parse(enteredAt);
  if (Number.isNaN(enteredMs) || Date.now() - enteredMs > TTL_MS) {
    exitImpersonation();
    return { kind: 'expired', previous };
  }

  return {
    kind: 'active',
    ctx: {
      tenantId,
      tenantName,
      tenantSlug,
      enteredAt,
      confirmed,
    },
  };
}

// ----- bridge to http.ts (module-scoped, set by the React provider) ---------
//
// http.ts can't reach into React state — it's a pure module. The provider
// installs these two hooks on mount; http.ts reads them on each request.

let activeHeaderProvider: (() => string | null) | null = null;
let confirmRequester: (() => Promise<boolean>) | null = null;

export function installImpersonationBridge(
  getHeader: () => string | null,
  requestConfirm: () => Promise<boolean>,
): void {
  activeHeaderProvider = getHeader;
  confirmRequester = requestConfirm;
}

export function uninstallImpersonationBridge(): void {
  activeHeaderProvider = null;
  confirmRequester = null;
}

export function getActingTenantHeader(): string | null {
  return activeHeaderProvider ? activeHeaderProvider() : null;
}

/**
 * For mutating requests (POST/PATCH/PUT/DELETE), call this before sending.
 * Returns true if the request may proceed, false if the operator declined
 * to confirm. When impersonation is inactive or already confirmed, returns
 * true immediately without prompting.
 */
export async function awaitImpersonationConfirmIfNeeded(): Promise<boolean> {
  if (!confirmRequester) return true; // no provider mounted yet (tests, etc.)
  return confirmRequester();
}

export const _internals = {
  TTL_MS,
  KEY_TENANT_ID,
  KEY_TENANT_NAME,
  KEY_TENANT_SLUG,
  KEY_ENTERED_AT,
  KEY_INTENT_TOKEN,
  KEY_CONFIRMED,
};
