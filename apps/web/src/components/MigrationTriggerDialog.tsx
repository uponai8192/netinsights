/**
 * Typed-destination-domain confirmation modal for kicking off a
 * migration from the Mappings page. Mirrors the CLI safety discipline:
 * the operator must type the destination domain exactly to confirm
 * before the writer runs (no-rollback live write).
 *
 * Flow:
 *   1. Modal opens → fetch the latest completed preflight for this
 *      mapping (the only valid migration input).
 *   2. If none exists, show "no completed preflight" CTA pointing at
 *      Source Domains.
 *   3. Otherwise, show source → dest preview, destination-domain
 *      confirmation input, dry-run toggle, Start button.
 *   4. On Start: POST /api/migration-runs, navigate to detail page.
 */

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { type DomainMapping } from '../api/domainMappings';
import { MigrationRunsApiError, startMigrationRun } from '../api/migrationRuns';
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
import { Alert, AlertDescription } from './ui/alert';
import { Input } from './ui/input';
import { Label } from './ui/label';

export interface MigrationTriggerDialogProps {
  mapping: DomainMapping | null;
  onClose: () => void;
}

type LoadState =
  | { kind: 'loading' }
  | { kind: 'no-preflight' }
  | { kind: 'ready'; preflight: PreflightRunSummary }
  | { kind: 'error'; message: string };

export function MigrationTriggerDialog({ mapping, onClose }: MigrationTriggerDialogProps) {
  const { getAccessTokenSilently } = useAuth();
  const navigate = useNavigate();

  const [load, setLoad] = useState<LoadState>({ kind: 'loading' });
  const [typed, setTyped] = useState('');
  const [dryRun, setDryRun] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  // Fetch latest preflight on mount. The parent passes a fresh `key`
  // (mapping.id) whenever a different mapping is selected so this
  // component fully remounts — form state stays bound to the mapping
  // it was created for, no manual reset needed.
  useEffect(() => {
    if (!mapping) return;
    let cancelled = false;
    void (async () => {
      try {
        const runs = await listPreflightRuns(getAccessTokenSilently, {
          mappingId: mapping.id,
        });
        if (cancelled) return;
        // listPreflightRuns returns most-recent first (backend ORDER BY
        // created_at DESC). The first completed row is what migration
        // wants — anything else is a half-finished or failed capture.
        const completed = runs.find((r) => r.status === 'completed');
        if (!completed) {
          setLoad({ kind: 'no-preflight' });
          return;
        }
        setLoad({ kind: 'ready', preflight: completed });
      } catch (err) {
        if (cancelled) return;
        const msg = err instanceof Error ? err.message : String(err);
        setLoad({ kind: 'error', message: msg });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [mapping, getAccessTokenSilently]);

  const canSubmit =
    load.kind === 'ready' && typed.trim() === (mapping?.destination_domain ?? '') && !submitting;

  async function handleSubmit() {
    if (load.kind !== 'ready') return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const accepted = await startMigrationRun(getAccessTokenSilently, load.preflight.id, {
        dryRun,
      });
      onClose();
      navigate(`/migration-runs/${accepted.run_id}`);
    } catch (err) {
      const msg =
        err instanceof MigrationRunsApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : String(err);
      setSubmitError(msg);
      setSubmitting(false);
    }
  }

  return (
    <AlertDialog
      open={mapping !== null}
      onOpenChange={(open) => {
        if (!open && !submitting) onClose();
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Run migration</AlertDialogTitle>
          <AlertDialogDescription>
            {mapping ? (
              <>
                Migrate <span className="text-foreground font-mono">{mapping.source_domain}</span> →{' '}
                <span className="text-foreground font-mono">{mapping.destination_domain}</span>?
                This is a live write to the destination platform with no rollback.
              </>
            ) : (
              'No mapping selected.'
            )}
          </AlertDialogDescription>
        </AlertDialogHeader>

        {load.kind === 'loading' && (
          <p className="text-muted-foreground text-sm">Loading latest preflight…</p>
        )}

        {load.kind === 'error' && (
          <Alert variant="destructive">
            <AlertDescription className="font-mono text-xs">{load.message}</AlertDescription>
          </Alert>
        )}

        {load.kind === 'no-preflight' && (
          <Alert variant="destructive">
            <AlertDescription>
              This mapping has no completed preflight capture. Run a preflight from{' '}
              <span className="font-mono">Source Domains</span> first, then come back here to
              migrate.
            </AlertDescription>
          </Alert>
        )}

        {load.kind === 'ready' && mapping && (
          <div className="space-y-4">
            <div className="border-muted-foreground/20 bg-muted/30 rounded border p-3 text-xs">
              <div className="text-muted-foreground">Using preflight</div>
              <div className="font-mono break-all">{load.preflight.id}</div>
              <div className="text-muted-foreground mt-2">Captured</div>
              <div className="font-mono">
                {load.preflight.completed_at ?? load.preflight.created_at}
              </div>
            </div>

            <div>
              <Label htmlFor="migration-confirm-domain">
                Type the destination domain exactly to confirm
              </Label>
              <Input
                id="migration-confirm-domain"
                className="mt-1 font-mono"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                placeholder={mapping.destination_domain}
                autoComplete="off"
                disabled={submitting}
              />
              <p className="text-muted-foreground mt-1 text-xs">
                Target: <span className="font-mono">{mapping.destination_domain}</span>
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

            {submitError && (
              <Alert variant="destructive">
                <AlertDescription className="font-mono text-xs">{submitError}</AlertDescription>
              </Alert>
            )}
          </div>
        )}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={submitting}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={(e) => {
              e.preventDefault();
              void handleSubmit();
            }}
            disabled={!canSubmit}
          >
            {submitting ? 'Starting…' : dryRun ? 'Start dry run' : 'Start migration'}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
