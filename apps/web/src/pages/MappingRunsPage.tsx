import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Clock, Loader2, XCircle } from 'lucide-react';
import { Link, useParams } from 'react-router-dom';

import { getMappingById } from '../api/domainMappings';
import {
  listMigrationRuns,
  type MigrationRunSummary,
  type MigrationStatus,
} from '../api/migrationRuns';
import { useAuth } from '../auth/useAuth';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Skeleton } from '../components/ui/skeleton';

/**
 * Past migration runs for one domain mapping.
 *
 * Lets the operator re-open the warnings + report of any past run after
 * navigating away from the post-migration screen. Each row links to the
 * existing MigrationRunDetailPage which renders the full report.
 *
 * Routed at /mappings/:id/runs; opened from the "Runs" button on each
 * row of MappingsPage.
 */
export function MappingRunsPage() {
  const { id } = useParams<{ id: string }>();
  const { getAccessTokenSilently } = useAuth();

  const mappingQuery = useQuery({
    queryKey: ['mapping', id],
    queryFn: () => getMappingById(getAccessTokenSilently, id!),
    enabled: !!id,
  });

  const runsQuery = useQuery({
    queryKey: ['migration-runs', { mappingId: id }],
    queryFn: () => listMigrationRuns(getAccessTokenSilently, { mappingId: id! }),
    enabled: !!id,
  });

  return (
    <div className="mx-auto max-w-4xl">
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-3xl font-bold tracking-tight">Migration runs</h1>
          {mappingQuery.data && (
            <p className="text-muted-foreground mt-1 truncate">
              <span className="font-mono">{mappingQuery.data.source_domain}</span>
              <span className="mx-2">→</span>
              <span className="font-mono">{mappingQuery.data.destination_domain}</span>
            </p>
          )}
        </div>
        <Link to="/mappings" className="text-muted-foreground hover:text-foreground text-sm">
          ← back to mappings
        </Link>
      </div>

      <div className="mt-8 space-y-3">
        {runsQuery.isLoading && (
          <>
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
          </>
        )}

        {runsQuery.isError && (
          <Alert variant="destructive">
            <AlertTitle>Couldn't load migration runs</AlertTitle>
            <AlertDescription>
              {(runsQuery.error as Error)?.message ?? 'Unknown error'}
            </AlertDescription>
          </Alert>
        )}

        {runsQuery.data && runsQuery.data.length === 0 && (
          <Card className="border-dashed">
            <CardContent className="text-muted-foreground p-6 text-center text-sm">
              No migration runs yet for this mapping.
            </CardContent>
          </Card>
        )}

        {runsQuery.data && runsQuery.data.map((run) => <RunRow key={run.id} run={run} />)}
      </div>
    </div>
  );
}

function RunRow({ run }: { run: MigrationRunSummary }) {
  const completedAt = run.completed_at ?? run.started_at ?? run.created_at;
  return (
    <Card className="hover:border-primary/30 transition-all duration-200">
      <CardContent className="p-4">
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <StatusBadge status={run.status} />
              <span className="text-muted-foreground text-sm">{formatTimestamp(completedAt)}</span>
            </div>
            <div className="text-muted-foreground font-mono text-xs">{run.id}</div>
            {run.error_message && (
              <div className="text-destructive truncate text-xs" title={run.error_message}>
                {run.error_message}
              </div>
            )}
          </div>
          <Button asChild variant="outline" size="sm">
            <Link to={`/migration-runs/${run.id}`}>View report</Link>
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function StatusBadge({ status }: { status: MigrationStatus }) {
  if (status === 'completed') {
    return (
      <Badge variant="secondary">
        <CheckCircle2 className="mr-1 h-3 w-3" />
        Completed
      </Badge>
    );
  }
  if (status === 'failed') {
    return (
      <Badge variant="destructive">
        <XCircle className="mr-1 h-3 w-3" />
        Failed
      </Badge>
    );
  }
  if (status === 'running') {
    return (
      <Badge variant="outline">
        <Loader2 className="mr-1 h-3 w-3 animate-spin" />
        Running
      </Badge>
    );
  }
  return (
    <Badge variant="outline">
      <Clock className="mr-1 h-3 w-3" />
      {status}
    </Badge>
  );
}

function formatTimestamp(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString();
}
