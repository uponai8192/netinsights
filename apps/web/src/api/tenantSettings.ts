/**
 * Typed client for the tenant settings API.
 *
 * Phase 1.4d: default_user_password (plaintext field, see
 * PRODUCT_SPEC.md § 2.3.1).
 * Phase 4-MVP (2026-05-29):
 *   - cloud_softphone_cid: plaintext display field (the Acrobits
 *     white-label CID, e.g. "MyVoip-1").
 *   - smtp_* (5 fields): per-tenant SMTP override. smtp_password is
 *     WRITE-ONLY: GET responses expose `smtp_password_set: boolean`
 *     instead of the value. PATCHing `smtp_password: ""` clears it.
 *
 * The extractDetail / request helpers duplicate apps/web/src/api/credentials.ts
 * almost verbatim. Lifting to a shared http.ts helper is overdue — flagged
 * for a small cleanup commit after Phase 1.5 makes the third use unambiguous.
 */

export interface TenantSettings {
  default_user_password: string;
  cloud_softphone_cid: string | null;
  outbound_proxy_server: string | null;
  smtp_from_address: string | null;
  smtp_hostname: string | null;
  smtp_port: string | null;
  smtp_username: string | null;
  smtp_password_set: boolean;
}

export interface TenantSettingsUpdate {
  default_user_password?: string;
  cloud_softphone_cid?: string | null;
  outbound_proxy_server?: string | null;
  smtp_from_address?: string | null;
  smtp_hostname?: string | null;
  smtp_port?: string | null;
  smtp_username?: string | null;
  /** Plaintext on the way in (write-only). Send "" to clear. */
  smtp_password?: string;
}

import { makeRequest, type TokenGetter } from './http';

export class TenantSettingsApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'TenantSettingsApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(TenantSettingsApiError);

export async function getTenantSettings(getToken: TokenGetter): Promise<TenantSettings> {
  return request<TenantSettings>(getToken, '/api/tenant/settings');
}

export async function updateTenantSettings(
  getToken: TokenGetter,
  updates: TenantSettingsUpdate,
): Promise<TenantSettings> {
  return request<TenantSettings>(getToken, '/api/tenant/settings', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  });
}
