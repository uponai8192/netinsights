/**
 * Typed client for the Phase 2-vi.3 preflight-runs API.
 *
 * Start a capture (POST → 202 with run_id + status='pending') then poll
 * GET /{run_id} until status is terminal (completed | failed). The full
 * detail shape is enormous (one nested list per captured entity type);
 * we keep entity-list rows loose because the SourceDomainsPage summary
 * only reads counts — a future preflight-detail page will define the
 * exhaustive per-entity schemas.
 */

import { makeRequest, type TokenGetter } from './http';

export type PreflightStatus = 'pending' | 'running' | 'completed' | 'failed';

export interface PreflightWarning {
  warning_code: string;
  severity: string;
  entity_type: string | null;
  entity_id: string | null;
  message: string;
  raw_response: unknown;
}

export interface PreflightRunAccepted {
  run_id: string;
  status: PreflightStatus;
}

/**
 * The full GET response. Entity lists are typed as unknown[] because the
 * SourceDomainsPage summary only needs `.length`. Add specific entity
 * shapes when a consumer needs the field values.
 */
export interface PreflightRunDetail {
  id: string;
  status: PreflightStatus;
  created_at: string;
  completed_at: string | null;
  error_message: string | null;
  warnings: PreflightWarning[];
  domain: unknown | null;
  addresses: unknown[];
  time_frames: unknown[];
  phone_numbers: unknown[];
  dial_rules: unknown[];
  users: unknown[];
  answer_rules: unknown[];
  auto_attendants: unknown[];
  call_queues: unknown[];
  call_queue_agents: unknown[];
  phones: unknown[];
  user_devices: unknown[];
  address_references: unknown[];
  auto_attendant_menu_nodes: unknown[];
}

export class PreflightRunsApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'PreflightRunsApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(PreflightRunsApiError);

export async function startPreflightRun(
  getToken: TokenGetter,
  mappingId: string,
): Promise<PreflightRunAccepted> {
  return request<PreflightRunAccepted>(getToken, '/api/preflight-runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mapping_id: mappingId }),
  });
}

export async function getPreflightRun(
  getToken: TokenGetter,
  runId: string,
): Promise<PreflightRunDetail> {
  return request<PreflightRunDetail>(getToken, `/api/preflight-runs/${encodeURIComponent(runId)}`);
}

export function isTerminalStatus(s: PreflightStatus): boolean {
  return s === 'completed' || s === 'failed';
}

/**
 * List-view row from GET /api/preflight-runs (optionally filtered by
 * mapping_id). Used by the migration-trigger UX to find the most-recent
 * completed capture for a mapping. Excludes the heavy per-entity
 * child collections — see PreflightRunDetail for the full shape.
 */
export interface PreflightRunSummary {
  id: string;
  mapping_id: string;
  status: PreflightStatus;
  error_message: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export async function listPreflightRuns(
  getToken: TokenGetter,
  options: { mappingId?: string } = {},
): Promise<PreflightRunSummary[]> {
  const qs = options.mappingId ? `?mapping_id=${encodeURIComponent(options.mappingId)}` : '';
  return request<PreflightRunSummary[]>(getToken, `/api/preflight-runs${qs}`);
}
