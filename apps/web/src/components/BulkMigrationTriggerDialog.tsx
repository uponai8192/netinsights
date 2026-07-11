/**
 * Bulk-trigger modal — start migrations for multiple mappings at once.
 * Mirrors the single-trigger dialog's safety discipline (no rollback)
 * with one typed-confirm gate for the whole batch.
 *
 * Flow:
 *   1. Modal opens → for each selected mapping, fetch latest completed
 *      preflight in parallel.
 *   2. Show per-mapping readiness (✓ preflight available / ✗ no preflight
 *      — that mapping is skipped).
 *   3. Operator types "MIGRATE" exactly once to confirm.
 *   4. POST /api/migration-runs in parallel for every ready mapping.
 *   5. Show per-mapping result. Successful mappings clear from the
 *      selection; failures stay selected so the operator can retry.
 */

import { useEffect, useState } from 'react';

import { type DomainMapping } from '../api/domainMappings';
import {
  MigrationRunsApiError,
  startMigrationRun,
  type MigrationRunAccepted,
} from '../api/migrationRuns';
import { listPreflightRuns, type PreflightRunSummary } from '../api/preflightRuns';
import { useAuth } from '../auth/useAuth';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from './ui/alert-dialog';
import { Input } from './ui/input';
import { Label } from './ui/label';

export interface BulkMigrationTriggerDialogProps {
  mappings: DomainMapping[];
  open: boolean;
  onClose: () => void;
  onResult: (succeededMappingIds: string[]) => void;
}

const CONFIRM_WORD = 'MIGRATE';

type PerMappingStatus =
  | { kind: 'loading' }
  | { kind: 'no-preflight' }
  | { kind: 'ready'; preflight: PreflightRunSummary }
  | { kind: 'lookup-error'; message: string }
  | { kind: 'submitting' }
  | { kind: 'submit-success'; run: MigrationRunAccepted }
  | { kind: 'submit-error'; message: string };

export function BulkMigrationTriggerDialog({
  mappings,
  open,
  onClose,
  onResult,
}: BulkMigrationTriggerDialogProps) {
  const { getAccessTokenSilently } = useAuth();
  const [statuses, setStatuses] = useState<Record<string, PerMappingStatus>>({});
  const [typed, setTyped] = useState('');
  const [dryRun, setDryRun] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Lookup latest preflight for each selected mapping when the dialog opens.
  // Parallel fetch — failures per mapping degrade gracefully into per-row error.
  // Parent passes a fresh `key` per open so this component fully remounts;
  // state initialization happens inside the async IIFE so React lint doesn't
  // flag a synchronous setState in the effect body.
  useEffect(() => {
    if (!open || mappings.length === 0) return;

    let cancelled = false;
    void (async () => {
      setStatuses(
        Object.fromEntries(
          mappings.map((m): [string, PerMappingStatus] => [m.id, { kind: 'loading' }]),
        ),
      );
      setTyped('');

      await Promise.all(
        mappings.map(async (m) => {
          try {
            const runs = await listPreflightRuns(getAccessTokenSilently, { mappingId: m.id });
            if (cancelled) return;
            const completed = runs.find((r) => r.status === 'completed');
            setStatuses((prev) => ({
              ...prev,
              [m.id]: completed
                ? { kind: 'ready', preflight: completed }
                : { kind: 'no-preflight' },
            }));
          } catch (err) {
            if (cancelled) return;
            const msg = err instanceof Error ? err.message : String(err);
            setStatuses((prev) => ({ ...prev, [m.id]: { kind: 'lookup-error', message: msg } }));
          }
        }),
      );
    })();

    return () => {
      cancelled = true;
    };
  }, [open, mappings, getAccessTokenSilently]);

  const readyMappings = mappings.filter((m) => statuses[m.id]?.kind === 'ready');
  const canSubmit = readyMappings.length > 0 && typed === CONFIRM_WORD && !submitting;
  const hasResults = mappings.some((m) => {
    const s = statuses[m.id];
    return s?.kind === 'submit-success' || s?.kind === 'submit-error';
  });

  async function handleSubmit() {
    setSubmitting(true);
    setStatuses((prev) => {
      const next = { ...prev };
      for (const m of readyMappings) next[m.id] = { kind: 'submitting' };
      return next;
    });

    const results = await Promise.all(
      readyMappings.map(async (m) => {
        const s = statuses[m.id];
        if (s?.kind !== 'ready') return { id: m.id, ok: false as const };
        try {
          const run = await startMigrationRun(getAccessTokenSilently, s.preflight.id, { dryRun });
          return { id: m.id, ok: true as const, run };
        } catch (err) {
          const msg =
            err instanceof MigrationRunsApiError
              ? err.detail
              : err instanceof Error
                ? err.message
                : String(err);
          return { id: m.id, ok: false as const, message: msg };
        }
      }),
    );

    setStatuses((prev) => {
      const next = { ...prev };
      for (const r of results) {
        next[r.id] = r.ok
          ? { kind: 'submit-success', run: r.run }
          : { kind: 'submit-error', message: r.message ?? 'Unknown error' };
      }
      return next;
    });

    const succeeded = results.filter((r) => r.ok).map((r) => r.id);
    onResult(succeeded);
    setSubmitting(false);
  }

  function handleClose() {
    if (submitting) return;
    onClose();
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) handleClose();
      }}
    >
      <AlertDialogContent className="max-w-2xl">
        <AlertDialogHeader>
          <AlertDialogTitle>Run {mappings.length} migrations</AlertDialogTitle>
          <AlertDialogDescription>
            Live writes to the destination platform with no rollback. Mappings without a completed
            preflight are skipped.
          </AlertDialogDescription>
        </AlertDialogHeader>

        <div className="max-h-72 space-y-2 overflow-y-auto">
          {mappings.map((m) => (
            <MappingRow key={m.id} mapping={m} status={statuses[m.id] ?? { kind: 'loading' }} />
          ))}
        </div>

        {!hasResults && (
          <div className="space-y-3">
            <div>
              <Label htmlFor="bulk-migration-confirm">
                Type <span className="font-mono font-semibold">MIGRATE</span> to confirm
              </Label>
              <Input
                id="bulk-migration-confirm"
                className="mt-1 font-mono"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                placeholder={CONFIRM_WORD}
                autoComplete="off"
                disabled={submitting}
              />
              <p className="text-muted-foreground mt-1 text-xs">
                {readyMappings.length} of {mappings.length} ready to migrate.
              </p>
            </div>

            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={dryRun}
                onChange={(e) => setDryRun(e.target.checked)}
                disabled={submitting}
              />
              <span>Dry run only (validates the chain — no destination writes)</span>
            </label>
          </div>
        )}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={submitting}>
            {hasResults ? 'Close' : 'Cancel'}
          </AlertDialogCancel>
          {!hasResults && (
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                void handleSubmit();
              }}
              disabled={!canSubmit}
            >
              {submitting
                ? 'Starting…'
                : dryRun
                  ? `Start ${readyMappings.length} dry runs`
                  : `Start ${readyMappings.length} migrations`}
            </AlertDialogAction>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function MappingRow({ mapping, status }: { mapping: DomainMapping; status: PerMappingStatus }) {
  return (
    <div className="border-muted-foreground/20 bg-muted/30 flex items-start justify-between gap-3 rounded border p-2 text-xs">
      <div className="min-w-0 flex-1">
        <div className="text-foreground truncate font-mono">
          {mapping.source_domain} → {mapping.destination_domain}
        </div>
      </div>
      <StatusPill status={status} />
    </div>
  );
}

function StatusPill({ status }: { status: PerMappingStatus }) {
  switch (status.kind) {
    case 'loading':
      return <span className="text-muted-foreground shrink-0">Loading…</span>;
    case 'no-preflight':
      return <span className="text-destructive shrink-0">No completed preflight</span>;
    case 'lookup-error':
      return (
        <span className="text-destructive shrink-0" title={status.message}>
          Lookup failed
        </span>
      );
    case 'ready':
      return <span className="text-muted-foreground shrink-0">Ready</span>;
    case 'submitting':
      return <span className="text-muted-foreground shrink-0">Starting…</span>;
    case 'submit-success':
      return <span className="text-success shrink-0">Started</span>;
    case 'submit-error':
      return (
        <span className="text-destructive max-w-[16rem] shrink-0 truncate" title={status.message}>
          Failed: {status.message}
        </span>
      );
  }
}
