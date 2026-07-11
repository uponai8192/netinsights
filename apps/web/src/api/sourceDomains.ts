/**
 * Typed client for the Phase 2-vi.1 source-domain discovery API.
 *
 * Wraps GET /api/source-domains?credential_id=... — returns every domain
 * the supplied platform credential can see (reseller-scoped credentials
 * enumerate child domains; domain-scoped credentials return a single
 * entry).
 *
 * The response is a compact list view (~4 fields per row) — the UI only
 * needs enough to render a picker row. Reseller credentials with 600+
 * domains keep the payload sub-megabyte under this shape; the full
 * Domain record (~40 fields) is one extra GET away if a caller needs
 * it.
 */

import { makeRequest, type TokenGetter } from './http';

export interface SourceDomain {
  domain: string;
  reseller: string | null;
  description: string | null;
  domain_type: string | null;
  /** 2026-06-24: capture-status overlay. null when no preflight has
   *  ever run for this source-domain + credential combo. Otherwise the
   *  most recent preflight_run's status — "pending" / "running" /
   *  "completed" / "failed". Lets the UI render a "Captured" badge
   *  and sort. */
  latest_preflight_status: string | null;
  /** ISO timestamp of when the most recent preflight completed.
   *  Null while in-flight or never-run. */
  latest_preflight_completed_at: string | null;
}

export class SourceDomainsApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'SourceDomainsApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(SourceDomainsApiError);

export async function listSourceDomains(
  getToken: TokenGetter,
  credentialId: string,
): Promise<SourceDomain[]> {
  return request<SourceDomain[]>(
    getToken,
    `/api/source-domains?credential_id=${encodeURIComponent(credentialId)}`,
  );
}

// ----- POST /api/source-domains/capture-mapping (Phase 2-vi.2b) -------------
//
// Resolves or materializes a domain_mappings row for a discovered source
// domain, using the source credential's default mapping rule. Idempotent
// on (tenant, source_domain) — the second call returns the same
// mapping_id with created=false. The mapping_id is what callers feed
// into POST /api/preflight-runs to start a capture.

export interface CaptureMappingResult {
  mapping_id: string;
  source_domain: string;
  destination_domain: string;
  same_domain_name: boolean;
  postscript_strategy: 'keep' | 'override';
  destination_postscript: string | null;
  destination_credential_id: string | null;
  created: boolean;
}

export async function captureMapping(
  getToken: TokenGetter,
  credentialId: string,
  sourceDomain: string,
): Promise<CaptureMappingResult> {
  return request<CaptureMappingResult>(getToken, '/api/source-domains/capture-mapping', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ credential_id: credentialId, source_domain: sourceDomain }),
  });
}
