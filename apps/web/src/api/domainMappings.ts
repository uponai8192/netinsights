/**
 * Typed client for the Phase 1.5 domain mappings API.
 *
 * Mirrors credentials.ts (1.4b) and tenantSettings.ts (1.4d). The
 * extractDetail / request helpers duplicate those files almost verbatim
 * — this is the third site of the boilerplate. Lifting to a shared
 * http.ts is flagged as a small follow-up commit after 1.5.
 */

export type PostscriptStrategy = 'keep' | 'override';

export interface DomainMapping {
  id: string;
  source_domain: string;
  destination_domain: string;
  same_domain_name: boolean;
  postscript_strategy: PostscriptStrategy;
  source_postscript: string | null;
  destination_postscript: string | null;
  notes: string | null;
  created_by_user_id: string;
  created_at: string;
  updated_at: string;
  // ISO-8601 timestamp of the most recent completed migration for this
  // mapping. Null when the mapping has never been migrated successfully.
  // Surfaced on MappingsPage as a "Migrated <date>" badge so operators
  // can see at-a-glance which customers have shipped.
  last_migrated_at: string | null;
}

export interface DomainMappingCreate {
  source_domain: string;
  destination_domain: string;
  same_domain_name: boolean;
  postscript_strategy: PostscriptStrategy;
  source_postscript?: string | null;
  destination_postscript?: string | null;
  notes?: string | null;
}

export interface DomainMappingUpdate {
  source_domain?: string;
  destination_domain?: string;
  same_domain_name?: boolean;
  postscript_strategy?: PostscriptStrategy;
  source_postscript?: string | null;
  destination_postscript?: string | null;
  notes?: string | null;
}

import { makeRequest, type TokenGetter } from './http';

export class DomainMappingApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'DomainMappingApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(DomainMappingApiError);

export async function listMappings(getToken: TokenGetter): Promise<DomainMapping[]> {
  return request<DomainMapping[]>(getToken, '/api/mappings');
}

export async function getMappingById(getToken: TokenGetter, id: string): Promise<DomainMapping> {
  return request<DomainMapping>(getToken, `/api/mappings/${encodeURIComponent(id)}`);
}

export async function createMapping(
  getToken: TokenGetter,
  req: DomainMappingCreate,
): Promise<DomainMapping> {
  return request<DomainMapping>(getToken, '/api/mappings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
}

export async function updateMapping(
  getToken: TokenGetter,
  id: string,
  updates: DomainMappingUpdate,
): Promise<DomainMapping> {
  return request<DomainMapping>(getToken, `/api/mappings/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  });
}

export async function deleteMapping(getToken: TokenGetter, id: string): Promise<void> {
  await request<void>(getToken, `/api/mappings/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    expect: 'void',
  });
}
