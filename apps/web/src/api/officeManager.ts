/**
 * Typed client for the NetInsights office-manager API.
 *
 * Wraps /api/office-manager/* — live read + write views over one
 * NetSapiens domain, scoped to one platform credential. Every call
 * carries credential_id + domain query params (mirrors the backend
 * router contract). Mirrors the sourceDomains.ts pattern: a
 * domain-scoped error class + a `request` built from the shared
 * `makeRequest` HTTP plumbing.
 */

import { makeRequest, type TokenGetter } from './http';

export interface OfficeUser {
  extension: string;
  name: string | null;
  email: string | null;
  department: string | null;
  recording_enabled: boolean | null;
}

export interface OfficeCallQueue {
  extension: string;
  description: string | null;
  dispatch_type: string | null;
  max_wait_timeout_minutes: number | null;
  recording_enabled: boolean | null;
}

export interface OfficeAutoAttendant {
  name: string;
  user_ext: string;
  starting_prompt: string | null;
  timeframes: string[];
}

/** Editable subset of user fields (PUT /users/{ext}). */
export interface UserUpdate {
  name_first_name?: string | null;
  name_last_name?: string | null;
  email?: string | null;
  department?: string | null;
  caller_id_name?: string | null;
  caller_id_number?: string | null;
}

/** Editable subset of call-queue fields (PUT /call-queues/{ext}). */
export interface CallQueueUpdate {
  description?: string | null;
  max_wait_timeout_minutes?: number | null;
  agent_dispatch_timeout_seconds?: number | null;
}

/** Raw CDR row — fields vary by platform, so this is an open bag. */
export type CallHistoryRecord = Record<string, unknown>;

/** CDR type filter values accepted by the backend. */
export type CdrType = 'Inbound' | 'Outbound' | 'On-net' | 'Off-net' | 'Missed' | 'Received';

export class OfficeManagerApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'OfficeManagerApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(OfficeManagerApiError);

function scope(credentialId: string, domain: string): string {
  return `credential_id=${encodeURIComponent(credentialId)}&domain=${encodeURIComponent(domain)}`;
}

// ----- Users ----------------------------------------------------------------

export async function listUsers(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
): Promise<OfficeUser[]> {
  return request<OfficeUser[]>(
    getToken,
    `/api/office-manager/users?${scope(credentialId, domain)}`,
  );
}

export async function getUser(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
  ext: string,
): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    getToken,
    `/api/office-manager/users/${encodeURIComponent(ext)}?${scope(credentialId, domain)}`,
  );
}

export async function updateUser(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
  ext: string,
  body: UserUpdate,
): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    getToken,
    `/api/office-manager/users/${encodeURIComponent(ext)}?${scope(credentialId, domain)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
}

// ----- Call queues ----------------------------------------------------------

export async function listCallQueues(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
): Promise<OfficeCallQueue[]> {
  return request<OfficeCallQueue[]>(
    getToken,
    `/api/office-manager/call-queues?${scope(credentialId, domain)}`,
  );
}

export async function updateCallQueue(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
  ext: string,
  body: CallQueueUpdate,
): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    getToken,
    `/api/office-manager/call-queues/${encodeURIComponent(ext)}?${scope(credentialId, domain)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
}

// ----- Auto attendants (read-only) ------------------------------------------

export async function listAutoAttendants(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
): Promise<OfficeAutoAttendant[]> {
  return request<OfficeAutoAttendant[]>(
    getToken,
    `/api/office-manager/auto-attendants?${scope(credentialId, domain)}`,
  );
}

// ----- Call history (CDRs) --------------------------------------------------

export async function listCallHistory(
  getToken: TokenGetter,
  credentialId: string,
  domain: string,
  params: {
    datetimeStart: string;
    datetimeEnd: string;
    type?: CdrType | null;
    limit?: number;
  },
): Promise<CallHistoryRecord[]> {
  const qs = new URLSearchParams({
    credential_id: credentialId,
    domain,
    datetime_start: params.datetimeStart,
    datetime_end: params.datetimeEnd,
    limit: String(params.limit ?? 100),
  });
  if (params.type) qs.set('type', params.type);
  return request<CallHistoryRecord[]>(getToken, `/api/office-manager/call-history?${qs.toString()}`);
}
