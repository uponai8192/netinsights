/**
 * Shared HTTP plumbing for the per-domain API clients.
 *
 * Each domain client (credentials.ts, tenantSettings.ts, domainMappings.ts)
 * defines its own XxxApiError class, then builds a domain-scoped `request`
 * via `makeRequest(XxxApiError)`. The per-domain function bodies call
 * `request(...)` exactly as they would have called the local copy.
 *
 * Phase 1.7.2 — every request reads the active impersonation tenant from
 * the impersonation module (set per-tab by ImpersonationProvider) and
 * sends it as X-Acting-Tenant when present. Mutating requests
 * (POST/PATCH/PUT/DELETE) also await the first-write confirm gate; an
 * unconfirmed-and-cancelled mutation throws the domain ApiError with
 * status 412 (Precondition Failed) so consumers can distinguish "user
 * declined" from a real server error.
 */

import { awaitImpersonationConfirmIfNeeded, getActingTenantHeader } from '../auth/impersonation';

export type TokenGetter = () => Promise<string>;

export type ApiErrorConstructor = new (
  status: number,
  detail: string,
) => Error & { status: number; detail: string };

export type RequestInitWithExpect = RequestInit & { expect?: 'json' | 'void' };

export async function extractDetail(res: Response): Promise<string> {
  const text = await res.text();
  if (!text) return res.statusText || 'request failed';
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
      const detail = (parsed as { detail: unknown }).detail;
      if (typeof detail === 'string') return detail;
      return JSON.stringify(detail);
    }
  } catch {
    // not JSON; fall through to raw text
  }
  return text;
}

function _isMutating(method: string | undefined): boolean {
  // Default fetch method is GET if unspecified; only the four mutating
  // verbs trigger the first-write gate. HEAD/OPTIONS are read-only.
  if (!method) return false;
  const m = method.toUpperCase();
  return m === 'POST' || m === 'PATCH' || m === 'PUT' || m === 'DELETE';
}

async function baseRequest<T>(
  getToken: TokenGetter,
  path: string,
  errorClass: ApiErrorConstructor,
  init: RequestInitWithExpect = {},
): Promise<T> {
  const { expect = 'json', ...rest } = init;

  // First-write gate: block mutating requests while impersonating-and-
  // not-yet-confirmed until the operator confirms (or cancels). When
  // impersonation is inactive or already confirmed, this resolves
  // immediately and adds no latency.
  if (_isMutating(rest.method)) {
    const ok = await awaitImpersonationConfirmIfNeeded();
    if (!ok) {
      throw new errorClass(412, 'Impersonation context not confirmed');
    }
  }

  const token = await getToken();
  const headers: Record<string, string> = {
    ...(rest.headers as Record<string, string> | undefined),
    Authorization: `Bearer ${token}`,
  };
  // X-Acting-Tenant signals admin impersonation to the backend. Sent
  // only when the impersonation module has an active tenant — otherwise
  // omitted entirely (backend honors absence as "no impersonation").
  const actingTenant = getActingTenantHeader();
  if (actingTenant) {
    headers['X-Acting-Tenant'] = actingTenant;
  }

  const res = await fetch(path, { ...rest, headers });
  if (!res.ok) {
    throw new errorClass(res.status, await extractDetail(res));
  }
  if (expect === 'void') return undefined as T;
  return (await res.json()) as T;
}

/**
 * Build a domain-scoped `request` function that closes over the domain's
 * error class. Call this once at module scope per domain client.
 */
export function makeRequest(errorClass: ApiErrorConstructor) {
  return <T>(getToken: TokenGetter, path: string, init: RequestInitWithExpect = {}): Promise<T> =>
    baseRequest<T>(getToken, path, errorClass, init);
}
