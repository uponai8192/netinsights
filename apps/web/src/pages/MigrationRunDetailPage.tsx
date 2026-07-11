import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Loader2,
  Octagon,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';

import {
  type MigrationRunDetail,
  type MigrationStatus,
  type ValidationEntityReport,
  type ValidationReport,
  getMigrationRun,
  isTerminalStatus,
  killMigrationRun,
  revalidateMigrationRun,
} from '../api/migrationRuns';
import { useAuth } from '../auth/useAuth';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '../components/ui/alert-dialog';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Skeleton } from '../components/ui/skeleton';

const POLL_INTERVAL_MS = 3000;

export function MigrationRunDetailPage() {
  const { runId } = useParams<{ runId: string }>();
  const { getAccessTokenSilently } = useAuth();
  const [run, setRun] = useState<MigrationRunDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const cancelledRef = useRef(false);

  // Initial load + poll loop until terminal. Cancelled on unmount.
  useEffect(() => {
    if (!runId) return;
    cancelledRef.current = false;

    void (async () => {
      try {
        for (;;) {
          if (cancelledRef.current) return;
          const detail = await getMigrationRun(getAccessTokenSilently, runId);
          if (cancelledRef.current) return;
          setRun(detail);
          if (isTerminalStatus(detail.status)) return;
          await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
        }
      } catch (err) {
        if (cancelledRef.current) return;
        const msg = err instanceof Error ? err.message : String(err);
        setLoadError(msg);
      }
    })();

    return () => {
      cancelledRef.current = true;
    };
  }, [runId, getAccessTokenSilently]);

  return (
    <div className="mx-auto max-w-4xl">
      <div className="mb-4">
        <Button asChild variant="ghost" size="sm">
          <Link to="/mappings">
            <ArrowLeft />
            Back to mappings
          </Link>
        </Button>
      </div>
      <h1 className="text-3xl font-bold tracking-tight">Migration run</h1>
      <p className="text-muted-foreground mt-2 font-mono text-xs break-all">{runId}</p>

      {loadError && (
        <Alert variant="destructive" className="mt-6">
          <AlertCircle />
          <AlertTitle>Couldn't load this run</AlertTitle>
          <AlertDescription className="font-mono text-xs">{loadError}</AlertDescription>
        </Alert>
      )}

      {run === null && !loadError && (
        <div className="mt-6 space-y-3" data-testid="migration-loading">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-48 w-full" />
        </div>
      )}

      {run !== null && <RunBody run={run} onUpdate={setRun} />}
    </div>
  );
}

function RunBody({
  run,
  onUpdate,
}: {
  run: MigrationRunDetail;
  onUpdate: (next: MigrationRunDetail) => void;
}) {
  return (
    <div className="mt-6 space-y-6">
      <StatusCard run={run} onUpdate={onUpdate} />
      {run.error_message && <ErrorCard message={run.error_message} />}
      {run.report && <ReportCard report={run.report} />}
      {isTerminalStatus(run.status) && <ValidationCard run={run} onUpdate={onUpdate} />}
    </div>
  );
}

function StatusCard({
  run,
  onUpdate,
}: {
  run: MigrationRunDetail;
  onUpdate: (next: MigrationRunDetail) => void;
}) {
  const canKill = !isTerminalStatus(run.status);
  return (
    <Card>
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-4">
          <div>
            <div className="text-muted-foreground text-xs uppercase">Status</div>
            <div className="mt-1 flex items-center gap-2">
              <StatusBadge status={run.status} />
              <span className="text-foreground font-medium">{statusLabel(run.status)}</span>
            </div>
            {canKill && <KillRunButton run={run} onUpdate={onUpdate} />}
          </div>
          <div className="text-right text-xs">
            <div className="text-muted-foreground">Started</div>
            <div className="font-mono">{run.started_at ?? '—'}</div>
            <div className="text-muted-foreground mt-2">Completed</div>
            <div className="font-mono">{run.completed_at ?? '—'}</div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

function KillRunButton({
  run,
  onUpdate,
}: {
  run: MigrationRunDetail;
  onUpdate: (next: MigrationRunDetail) => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const [open, setOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleConfirm() {
    setSubmitting(true);
    setError(null);
    try {
      const next = await killMigrationRun(getAccessTokenSilently, run.id);
      onUpdate(next);
      setOpen(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <Button variant="destructive" size="sm" className="mt-3" onClick={() => setOpen(true)}>
        <Octagon />
        Kill run
      </Button>
      <AlertDialog
        open={open}
        onOpenChange={(o) => {
          if (!o && !submitting) setOpen(false);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Kill this migration run?</AlertDialogTitle>
            <AlertDialogDescription>
              The worker task will be revoked and the run marked failed. Any writes already made to
              the destination platform stay — there is no rollback. The mapping unlocks immediately
              so you can re-trigger.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {error && (
            <Alert variant="destructive">
              <AlertDescription className="font-mono text-xs">{error}</AlertDescription>
            </Alert>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={submitting}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                void handleConfirm();
              }}
              disabled={submitting}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {submitting ? 'Killing…' : 'Kill run'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function StatusBadge({ status }: { status: MigrationStatus }) {
  if (status === 'completed') {
    return (
      <Badge variant="success" className="gap-1">
        <CheckCircle2 className="h-3 w-3" />
        completed
      </Badge>
    );
  }
  if (status === 'failed') {
    return (
      <Badge variant="destructive" className="gap-1">
        <XCircle className="h-3 w-3" />
        failed
      </Badge>
    );
  }
  return (
    <Badge variant="secondary" className="gap-1">
      <Loader2 className="h-3 w-3 animate-spin" />
      {status}
    </Badge>
  );
}

function statusLabel(s: MigrationStatus): string {
  if (s === 'pending') return 'Waiting for worker to pick up the run';
  if (s === 'running') return 'Migration in progress — polling for updates';
  if (s === 'completed') return 'Migration completed';
  return 'Migration failed';
}

function ErrorCard({ message }: { message: string }) {
  return (
    <Alert variant="destructive">
      <AlertCircle />
      <AlertTitle>Run failed</AlertTitle>
      <AlertDescription className="font-mono text-xs break-all">{message}</AlertDescription>
    </Alert>
  );
}

function ReportCard({ report }: { report: NonNullable<MigrationRunDetail['report']> }) {
  const entries = Object.entries(report.entity_counts);
  return (
    <div className="space-y-6">
      <Card>
        <CardContent className="p-5">
          <h2 className="text-lg font-semibold">Summary</h2>
          <div className="text-muted-foreground mt-1 text-sm">
            {report.source_domain} → {report.destination_domain}
            {report.duration_seconds !== null && (
              <> &middot; {report.duration_seconds.toFixed(1)}s</>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="p-5">
          <h2 className="text-lg font-semibold">Entity counts</h2>
          {entries.length === 0 ? (
            <p className="text-muted-foreground mt-2 text-sm">No entities written.</p>
          ) : (
            <div className="mt-3 overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead className="border-b">
                  <tr className="text-muted-foreground text-left text-xs uppercase">
                    <th className="py-2 pr-4">Entity</th>
                    <th className="py-2 pr-4 text-right">Source</th>
                    <th className="py-2 pr-4 text-right">Created</th>
                    <th className="py-2 pr-4 text-right">Skipped</th>
                    <th className="py-2 pr-4 text-right">Patched</th>
                    <th className="py-2 text-right">Failed</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map(([entity, counts]) => (
                    <tr key={entity} className="border-b last:border-0">
                      <td className="py-2 pr-4 font-mono">{entity}</td>
                      <td className="py-2 pr-4 text-right font-mono">{counts.source}</td>
                      <td className="py-2 pr-4 text-right font-mono">{counts.created}</td>
                      <td className="py-2 pr-4 text-right font-mono">{counts.skipped}</td>
                      <td className="py-2 pr-4 text-right font-mono">{counts.patched}</td>
                      <td
                        className={`py-2 text-right font-mono ${counts.failed > 0 ? 'text-destructive font-semibold' : ''}`}
                      >
                        {counts.failed}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {report.warnings.length > 0 && (
        <Card>
          <CardContent className="p-5">
            <h2 className="text-lg font-semibold">
              Warnings <span className="text-muted-foreground">({report.warnings.length})</span>
            </h2>
            <ul className="mt-3 space-y-2">
              {report.warnings.map((w, i) => (
                <li
                  key={i}
                  className="border-muted-foreground/20 bg-muted/30 rounded border-l-2 p-3 text-xs"
                >
                  {w}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {report.errors.length > 0 && (
        <Card>
          <CardContent className="p-5">
            <h2 className="text-destructive text-lg font-semibold">
              Errors ({report.errors.length})
            </h2>
            <ul className="mt-3 space-y-2">
              {report.errors.map((e, i) => (
                <li
                  key={i}
                  className="border-destructive/30 bg-destructive/5 rounded border-l-2 p-3 font-mono text-xs"
                >
                  {e}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function ValidationCard({
  run,
  onUpdate,
}: {
  run: MigrationRunDetail;
  onUpdate: (next: MigrationRunDetail) => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const report = run.validation_report;

  async function handleRevalidate() {
    setSubmitting(true);
    setError(null);
    try {
      const next = await revalidateMigrationRun(getAccessTokenSilently, run.id);
      onUpdate(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card>
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="text-lg font-semibold">Validation</h2>
              {report && <ValidationOverallBadge status={report.overall_status} />}
            </div>
            <p className="text-muted-foreground mt-1 text-xs">
              Re-fetches each entity type's destination list and diffs against what this run
              recorded writing. Catches Atlantech silent drops / reseller strips / eventual-
              consistency lag that the writer's at-write verification can't.
            </p>
            {report?.duration_seconds !== undefined && report.dest_domain && (
              <p className="text-muted-foreground mt-1 font-mono text-xs">
                {report.dest_domain} · {report.duration_seconds}s · {report.completed_at}
              </p>
            )}
          </div>
          <Button variant="outline" size="sm" onClick={handleRevalidate} disabled={submitting}>
            <RefreshCw className={submitting ? 'animate-spin' : ''} />
            {submitting ? 'Re-validating…' : 'Re-validate'}
          </Button>
        </div>

        {error && (
          <Alert variant="destructive" className="mt-3">
            <AlertDescription className="font-mono text-xs">{error}</AlertDescription>
          </Alert>
        )}

        {!report && !submitting && (
          <p className="text-muted-foreground mt-4 text-sm">
            No validation report yet — click Re-validate to run.
          </p>
        )}

        {report?.error && (
          <Alert variant="destructive" className="mt-3">
            <AlertDescription className="font-mono text-xs">{report.error}</AlertDescription>
          </Alert>
        )}

        {report && report.entities.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="border-b">
                <tr className="text-muted-foreground text-left text-xs uppercase">
                  <th className="py-2 pr-4">Entity</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 pr-4 text-right">Recorded</th>
                  <th className="py-2 pr-4 text-right">Verified</th>
                  <th className="py-2 text-right">Absent</th>
                </tr>
              </thead>
              <tbody>
                {report.entities.map((e) => (
                  <ValidationEntityRow key={e.entity_type} entity={e} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function ValidationOverallBadge({ status }: { status: ValidationReport['overall_status'] }) {
  if (status === 'pass') {
    return (
      <Badge variant="success" className="gap-1">
        <ShieldCheck className="h-3 w-3" />
        pass
      </Badge>
    );
  }
  if (status === 'fail' || status === 'error') {
    return (
      <Badge variant="destructive" className="gap-1">
        <ShieldAlert className="h-3 w-3" />
        {status}
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="gap-1">
      <ShieldAlert className="h-3 w-3" />
      partial
    </Badge>
  );
}

function ValidationEntityRow({ entity }: { entity: ValidationEntityReport }) {
  const [expanded, setExpanded] = useState(false);
  const hasAbsent = entity.absent.length > 0;

  return (
    <>
      <tr className="border-b last:border-0">
        <td className="py-2 pr-4 font-mono">{entity.entity_type}</td>
        <td className="py-2 pr-4">
          <ValidationStatusBadge status={entity.status} />
          {entity.note && (
            <span className="text-muted-foreground ml-2 text-xs italic">{entity.note}</span>
          )}
        </td>
        <td className="py-2 pr-4 text-right font-mono">{entity.recorded}</td>
        <td className="py-2 pr-4 text-right font-mono">{entity.verified}</td>
        <td
          className={`py-2 text-right font-mono ${hasAbsent ? 'text-destructive font-semibold' : ''}`}
        >
          {hasAbsent ? (
            <button
              type="button"
              onClick={() => setExpanded((x) => !x)}
              className="hover:underline"
            >
              {entity.absent.length} {expanded ? '▼' : '▶'}
            </button>
          ) : (
            entity.absent.length
          )}
        </td>
      </tr>
      {expanded && hasAbsent && (
        <tr>
          <td colSpan={5} className="bg-muted/30 border-b p-3">
            <ul className="space-y-1 font-mono text-xs">
              {entity.absent.map((a, i) => (
                <li key={i}>
                  <span className="text-muted-foreground">source=</span>
                  {a.source_entity_id} <span className="text-muted-foreground">expected dest=</span>
                  {a.destination_entity_id}
                </li>
              ))}
            </ul>
          </td>
        </tr>
      )}
    </>
  );
}

function ValidationStatusBadge({ status }: { status: ValidationEntityReport['status'] }) {
  if (status === 'pass') {
    return (
      <Badge variant="success" className="gap-1">
        <CheckCircle2 className="h-3 w-3" />
        pass
      </Badge>
    );
  }
  if (status === 'fail') {
    return (
      <Badge variant="destructive" className="gap-1">
        <XCircle className="h-3 w-3" />
        fail
      </Badge>
    );
  }
  if (status === 'error') {
    return (
      <Badge variant="destructive" className="gap-1">
        <AlertCircle className="h-3 w-3" />
        error
      </Badge>
    );
  }
  return <Badge variant="outline">unsupported</Badge>;
}

// Re-export for tests
export { POLL_INTERVAL_MS };
