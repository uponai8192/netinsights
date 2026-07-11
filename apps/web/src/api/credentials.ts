/**
 * Typed client for the Phase 1.4b credentials API.
 *
 * Each function takes the Auth0 token getter (matching the `authedFetch`
 * convention) and returns parsed JSON. Non-2xx responses throw a
 * `CredentialApiError` with the HTTP status and a `detail` string parsed from
 * the FastAPI `{detail: "..."}` shape (falling back to raw text).
 *
 * Plaintext invariant: `secret_payload` lives in `CredentialCreateRequest` on
 * the wire and never appears in any response shape. `CredentialResponse`
 * mirrors the backend pydantic model exactly — no encrypted_dek /
 * encrypted_payload / iv / auth_tag fields are reachable here.
 */

export type CredentialRole = 'source' | 'destination';
export type AuthMethod = 'oauth2_password_grant' | 'api_key';
export type ProbeStatus = 'ok' | 'failed';

export interface Credential {
  id: string;
  label: string;
  role: CredentialRole;
  base_url: string;
  auth_method: AuthMethod;
  last_validated_at: string | null;
  last_validation_error: string | null;
  rate_limit_rps: number | null;
  rate_limit_burst: number | null;
  created_at: string;
  updated_at: string;
  // Phase 4-MVP 2026-06-01: per-credential portal scraper auth used
  // by the AA portal writer. portal_username is plaintext on the
  // wire (it's a userid, not a secret); portal_password is WRITE-only
  // — the response exposes `portal_credentials_set: boolean` so the
  // UI can show a "configured" state without round-tripping the
  // secret.
  portal_username: string | null;
  portal_credentials_set: boolean;
  /** Atlantech reseller / territory name (e.g., "My-VoIP"). Required
   *  on writes to /ns-api/v2/domains on core1-rkv hosts. Null when
   *  unset; writers skip passing the parameter then. */
  reseller: string | null;
}

export interface ProbeResult {
  status: ProbeStatus;
  error: string | null;
  latency_ms: number;
  http_status: number | null;
  checked_at: string;
}

export interface CredentialCreateRequest {
  label: string;
  role: CredentialRole;
  base_url: string;
  auth_method: AuthMethod;
  secret_payload: string;
  // Optional portal scraper auth (used by the AA portal writer on
  // destination credentials). Leave blank to skip — the writer then
  // falls back to the operator's ATLANTECH_PORTAL_PASSWORD env var.
  portal_username?: string | null;
  portal_password?: string | null;
  reseller?: string | null;
}

export interface CredentialCreateResponse {
  credential: Credential;
  probe: ProbeResult;
}

/** PATCH /credentials/{id}/portal-auth. Both fields optional. null =
 *  no change; "" = clear; non-empty = new value. */
export interface CredentialPortalAuthUpdate {
  portal_username?: string | null;
  portal_password?: string | null;
}

/** PATCH /credentials/{id}. All fields optional. Omit a field for "no
 *  change". For the clearable fields (rate_limit_*,
 *  provisioning_core_server), send explicit `null` to clear.
 *  secret_payload, when sent, must be the same JSON-encoded payload
 *  shape as create (the route re-encrypts and re-probes). */
export interface CredentialUpdateRequest {
  label?: string;
  base_url?: string;
  rate_limit_rps?: number | null;
  rate_limit_burst?: number | null;
  provisioning_core_server?: string | null;
  reseller?: string | null;
  secret_payload?: string;
}

export interface CredentialUpdateResponse {
  credential: Credential;
  /** Probe result when base_url or secret_payload changed; null when
   *  only metadata fields (label, rate limits, core-server) changed. */
  probe: ProbeResult | null;
}

import { makeRequest, type TokenGetter } from './http';

export class CredentialApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'CredentialApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(CredentialApiError);

export async function listCredentials(getToken: TokenGetter): Promise<Credential[]> {
  return request<Credential[]>(getToken, '/api/credentials');
}

export async function getCredentialById(getToken: TokenGetter, id: string): Promise<Credential> {
  return request<Credential>(getToken, `/api/credentials/${encodeURIComponent(id)}`);
}

export async function createCredential(
  getToken: TokenGetter,
  req: CredentialCreateRequest,
): Promise<CredentialCreateResponse> {
  return request<CredentialCreateResponse>(getToken, '/api/credentials', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
}

export async function updateCredentialPortalAuth(
  getToken: TokenGetter,
  id: string,
  body: CredentialPortalAuthUpdate,
): Promise<Credential> {
  return request<Credential>(getToken, `/api/credentials/${encodeURIComponent(id)}/portal-auth`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export async function updateCredential(
  getToken: TokenGetter,
  id: string,
  body: CredentialUpdateRequest,
): Promise<CredentialUpdateResponse> {
  return request<CredentialUpdateResponse>(getToken, `/api/credentials/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export async function deleteCredential(getToken: TokenGetter, id: string): Promise<void> {
  await request<void>(getToken, `/api/credentials/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    expect: 'void',
  });
}

export async function probeCredential(getToken: TokenGetter, id: string): Promise<ProbeResult> {
  return request<ProbeResult>(getToken, `/api/credentials/${encodeURIComponent(id)}/probe`, {
    method: 'POST',
  });
}

// ----- default mapping rule (Phase 2-vi.2b) ---------------------------------
//
// Source credentials carry a per-credential default mapping rule. When set,
// the capture-mapping endpoint synthesizes a domain_mappings row for any
// discovered source domain on demand — so an operator running a reseller
// credential with 600+ child domains doesn't have to hand-configure each.
//
// All four payload fields are null when the rule isn't configured;
// is_configured is the derived UI flag (true iff the rule is complete
// enough to materialize a mapping at capture time).

export interface DefaultMapping {
  credential_id: string;
  destination_credential_id: string | null;
  same_domain_name: boolean | null;
  postscript_strategy: 'keep' | 'override' | null;
  destination_postscript: string | null;
  source_postscript: string | null;
  is_configured: boolean;
}

export interface DefaultMappingUpdate {
  destination_credential_id?: string | null;
  same_domain_name: boolean;
  postscript_strategy: 'keep' | 'override';
  destination_postscript?: string | null;
  source_postscript?: string | null;
}

export async function getDefaultMapping(
  getToken: TokenGetter,
  credentialId: string,
): Promise<DefaultMapping> {
  return request<DefaultMapping>(
    getToken,
    `/api/credentials/${encodeURIComponent(credentialId)}/default-mapping`,
  );
}

export async function setDefaultMapping(
  getToken: TokenGetter,
  credentialId: string,
  body: DefaultMappingUpdate,
): Promise<DefaultMapping> {
  return request<DefaultMapping>(
    getToken,
    `/api/credentials/${encodeURIComponent(credentialId)}/default-mapping`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
}
