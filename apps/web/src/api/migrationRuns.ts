/**
 * Typed client for the Phase 4 portal Phase 1 migration-runs API.
 *
 * Start a migration (POST → 202 with run_id + status='pending') then
 * poll GET /{run_id} until status is terminal (completed | failed).
 * Mirrors the preflightRuns.ts shape exactly — same TokenGetter,
 * same error-class wrapper, same isTerminalStatus helper.
 *
 * The full GET response includes the D8 validation report
 * (source_domain, destination_domain, duration_seconds, entity_counts
 * dict, warnings list, errors list). ``report`` is ``null`` while the
 * run is pending or running; clients should key off ``status`` too.
 */

import { makeRequest, type TokenGetter } from './http';

export type MigrationStatus = 'pending' | 'running' | 'completed' | 'failed';

export interface MigrationEntityCount {
  source: number;
  created: number;
  skipped: number;
  patched: number;
  failed: number;
}

export interface MigrationReport {
  source_domain: string | null;
  destination_domain: string | null;
  started_at: string | null;
  completed_at: string | null;
  duration_seconds: number | null;
  entity_counts: Record<string, MigrationEntityCount>;
  warnings: string[];
  errors: string[];
}

export interface MigrationRunAccepted {
  run_id: string;
  status: MigrationStatus;
}

export interface MigrationRunSummary {
  id: string;
  mapping_id: string;
  preflight_run_id: string;
  status: MigrationStatus;
  started_at: string | null;
  completed_at: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface MigrationRunDetail extends MigrationRunSummary {
  celery_task_id: string | null;
  report: MigrationReport | null;
  validation_report: ValidationReport | null;
}

export type ValidationOverallStatus = 'pass' | 'fail' | 'partial' | 'error';

export interface ValidationAbsentEntity {
  source_entity_id: string;
  destination_entity_id: string;
  expected_match_key: string;
}

export interface ValidationEntityReport {
  entity_type: string;
  status: 'pass' | 'fail' | 'unsupported' | 'error';
  recorded: number;
  verified: number;
  absent: ValidationAbsentEntity[];
  note?: string;
}

export interface ValidationReport {
  completed_at: string;
  duration_seconds?: number;
  overall_status: ValidationOverallStatus;
  retry_window_s?: number;
  dest_domain?: string;
  entities: ValidationEntityReport[];
  error?: string;
}

export class MigrationRunsApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'MigrationRunsApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(MigrationRunsApiError);

export async function startMigrationRun(
  getToken: TokenGetter,
  preflightRunId: string,
  options: { dryRun?: boolean } = {},
): Promise<MigrationRunAccepted> {
  return request<MigrationRunAccepted>(getToken, '/api/migration-runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      preflight_run_id: preflightRunId,
      dry_run: options.dryRun ?? false,
    }),
  });
}

export async function getMigrationRun(
  getToken: TokenGetter,
  runId: string,
): Promise<MigrationRunDetail> {
  return request<MigrationRunDetail>(getToken, `/api/migration-runs/${encodeURIComponent(runId)}`);
}

export async function listMigrationRuns(
  getToken: TokenGetter,
  options: { mappingId?: string } = {},
): Promise<MigrationRunSummary[]> {
  const qs = options.mappingId ? `?mapping_id=${encodeURIComponent(options.mappingId)}` : '';
  return request<MigrationRunSummary[]>(getToken, `/api/migration-runs${qs}`);
}

export function isTerminalStatus(s: MigrationStatus): boolean {
  return s === 'completed' || s === 'failed';
}

export async function killMigrationRun(
  getToken: TokenGetter,
  runId: string,
): Promise<MigrationRunDetail> {
  return request<MigrationRunDetail>(
    getToken,
    `/api/migration-runs/${encodeURIComponent(runId)}/kill`,
    { method: 'POST' },
  );
}

export async function revalidateMigrationRun(
  getToken: TokenGetter,
  runId: string,
): Promise<MigrationRunDetail> {
  return request<MigrationRunDetail>(
    getToken,
    `/api/migration-runs/${encodeURIComponent(runId)}/validate`,
    { method: 'POST' },
  );
}
