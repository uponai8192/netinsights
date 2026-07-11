import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, ArrowLeftRight, CheckCircle2, Clock, Play, Plus, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';

import {
  type DomainMapping,
  DomainMappingApiError,
  deleteMapping,
  listMappings,
} from '../api/domainMappings';
import { useAuth } from '../auth/useAuth';
import { BulkMigrationTriggerDialog } from '../components/BulkMigrationTriggerDialog';
import { FormCallout } from '../components/FormCallout';
import { MigrationTriggerDialog } from '../components/MigrationTriggerDialog';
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

type PageBanner = { kind: 'success'; text: string } | { kind: 'error'; text: string };

export type MappingBannerState =
  | { kind: 'create-success'; sourceDomain: string }
  | { kind: 'update-success'; sourceDomain: string };

function bannerFromLocation(state: unknown): PageBanner | null {
  if (!state || typeof state !== 'object') return null;
  const inner = (state as { bannerState?: MappingBannerState }).bannerState;
  if (!inner) return null;
  if (inner.kind === 'create-success') {
    return { kind: 'success', text: `Mapping for '${inner.sourceDomain}' created` };
  }
  return { kind: 'success', text: `Mapping for '${inner.sourceDomain}' updated` };
}

export function MappingsPage() {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();

  const [banner, setBanner] = useState<PageBanner | null>(() => bannerFromLocation(location.state));
  const [modalMapping, setModalMapping] = useState<DomainMapping | null>(null);
  const [migrateMapping, setMigrateMapping] = useState<DomainMapping | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [bulkDialogOpen, setBulkDialogOpen] = useState(false);

  // Consume location.state once so a refresh doesn't re-show the banner.
  useEffect(() => {
    if (location.state) navigate(location.pathname, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const listQuery = useQuery<DomainMapping[], Error>({
    queryKey: ['mappings'],
    queryFn: () => listMappings(getAccessTokenSilently),
  });

  const deleteMut = useMutation<
    void,
    DomainMappingApiError,
    string,
    { prev: DomainMapping[] | undefined }
  >({
    mutationFn: (id) => deleteMapping(getAccessTokenSilently, id),
    onMutate: async (id) => {
      await queryClient.cancelQueries({ queryKey: ['mappings'] });
      const prev = queryClient.getQueryData<DomainMapping[]>(['mappings']);
      queryClient.setQueryData<DomainMapping[]>(
        ['mappings'],
        (cur) => cur?.filter((m) => m.id !== id) ?? [],
      );
      return { prev };
    },
    onError: (_err, _id, ctx) => {
      if (ctx?.prev) queryClient.setQueryData(['mappings'], ctx.prev);
      setBanner({ kind: 'error', text: 'Delete failed. Try again.' });
    },
    onSettled: () => setModalMapping(null),
  });

  function onConfirmDelete(mapping: DomainMapping) {
    deleteMut.mutate(mapping.id, {
      onSuccess: () => {
        setBanner({
          kind: 'success',
          text: `Mapping for '${mapping.source_domain}' deleted`,
        });
      },
    });
  }

  function toggleSelected(id: string) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function clearSelection() {
    setSelectedIds(new Set());
  }

  const selectedMappings = (listQuery.data ?? []).filter((m) => selectedIds.has(m.id));

  return (
    <div className="mx-auto max-w-3xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Domain mappings</h1>
        <Button asChild>
          <Link to="/mappings/new">
            <Plus />
            Add a new mapping
          </Link>
        </Button>
      </div>
      <p className="text-muted-foreground mt-2">
        Configure how the migration tool translates each source domain to its destination domain.
        One mapping per source domain.
      </p>

      <div className="mt-6">
        <FormCallout title="What goes here" storageKey="mappings-page-callout-dismissed">
          One mapping per source domain. Each describes which destination domain it moves to and
          whether the internal postscript changes. Example: migrating <code>acme.viirtue.com</code>{' '}
          to <code>acme.uponai-voip.com</code> with the postscript <code>.mv</code> becoming{' '}
          <code>.myvoip</code>.
        </FormCallout>
      </div>

      {banner && <Banner banner={banner} onDismiss={() => setBanner(null)} />}

      <div className="mt-8 space-y-3">
        {listQuery.isLoading && <MappingsLoadingSkeleton />}
        {listQuery.isError && (
          <ErrorCard message={listQuery.error.message} onRetry={() => void listQuery.refetch()} />
        )}
        {listQuery.data && listQuery.data.length === 0 && <EmptyState />}
        {listQuery.data?.map((m) => (
          <MappingRow
            key={m.id}
            mapping={m}
            selected={selectedIds.has(m.id)}
            onToggleSelected={() => toggleSelected(m.id)}
            onDeleteRequest={() => setModalMapping(m)}
            onMigrateRequest={() => setMigrateMapping(m)}
          />
        ))}
      </div>

      {selectedIds.size > 0 && (
        <BulkActionBar
          count={selectedIds.size}
          onMigrate={() => setBulkDialogOpen(true)}
          onClear={clearSelection}
        />
      )}

      <AlertDialog
        open={modalMapping !== null}
        onOpenChange={(open) => {
          if (!open) setModalMapping(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete mapping?</AlertDialogTitle>
            <AlertDialogDescription>
              Delete the mapping for{' '}
              <span className="text-foreground font-mono">{modalMapping?.source_domain}</span>? The
              audit-log entry of the deletion is permanent.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteMut.isPending}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                if (modalMapping) onConfirmDelete(modalMapping);
              }}
              disabled={deleteMut.isPending}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {deleteMut.isPending ? 'Deleting…' : 'Delete'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <MigrationTriggerDialog
        key={migrateMapping?.id ?? 'none'}
        mapping={migrateMapping}
        onClose={() => setMigrateMapping(null)}
      />

      <BulkMigrationTriggerDialog
        key={bulkDialogOpen ? `bulk-${selectedMappings.length}` : 'bulk-closed'}
        mappings={selectedMappings}
        open={bulkDialogOpen}
        onClose={() => setBulkDialogOpen(false)}
        onResult={(succeededIds) => {
          if (succeededIds.length === 0) return;
          setSelectedIds((prev) => {
            const next = new Set(prev);
            for (const id of succeededIds) next.delete(id);
            return next;
          });
          setBanner({
            kind: 'success',
            text: `Started ${succeededIds.length} migration${succeededIds.length === 1 ? '' : 's'}`,
          });
        }}
      />
    </div>
  );
}

// ----- sub-components --------------------------------------------------------

function Banner({ banner, onDismiss }: { banner: PageBanner; onDismiss: () => void }) {
  return (
    <Alert variant={banner.kind === 'success' ? 'success' : 'destructive'} className="mt-6">
      {banner.kind === 'success' ? <CheckCircle2 /> : <AlertCircle />}
      <AlertDescription className="flex items-start justify-between gap-4">
        <p className="flex-1">{banner.text}</p>
        <Button variant="outline" size="sm" onClick={onDismiss}>
          Dismiss
        </Button>
      </AlertDescription>
    </Alert>
  );
}

function EmptyState() {
  return (
    <Card>
      <CardContent className="flex flex-col items-center gap-4 p-12 text-center">
        <ArrowLeftRight
          className="text-muted-foreground h-12 w-12"
          data-testid="empty-state-icon"
        />
        <div>
          <h3 className="text-lg font-semibold">No mappings yet</h3>
          <p className="text-muted-foreground mt-1 text-sm">
            Add a domain mapping rule for each source domain you plan to migrate.
          </p>
        </div>
        <Button asChild>
          <Link to="/mappings/new">
            <Plus />
            Add a new mapping
          </Link>
        </Button>
      </CardContent>
    </Card>
  );
}

function MappingsLoadingSkeleton() {
  return (
    <div className="space-y-3" data-testid="mappings-loading">
      {[0, 1, 2, 3, 4].map((i) => (
        <Card key={i}>
          <CardContent className="p-5">
            <div className="space-y-2">
              <Skeleton className="h-5 w-80" />
              <Skeleton className="h-4 w-48" />
            </div>
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

function modeBadgeVariant(m: DomainMapping): 'secondary' | 'mode-domain' | 'mode-postscript' {
  if (m.postscript_strategy === 'override') return 'mode-postscript';
  if (!m.same_domain_name) return 'mode-domain';
  return 'secondary';
}

function ErrorCard({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <Alert variant="destructive">
      <AlertCircle />
      <AlertTitle>Couldn't load mappings</AlertTitle>
      <AlertDescription className="flex items-start justify-between gap-3">
        <span className="flex-1 font-mono text-xs">{message}</span>
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      </AlertDescription>
    </Alert>
  );
}

function formatMigratedAt(iso: string): string {
  // Compact, operator-friendly: "May 27, 2026 2:16 PM" — no seconds, no
  // timezone label since the badge sits next to the source/dest domain
  // and the operator will mentally treat it as "when did we ship this
  // customer." Falls back to the raw string on parse failure.
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

function modeLabel(m: DomainMapping): string {
  const src = m.source_postscript ?? '∅';
  const dst = m.destination_postscript ?? '∅';
  if (m.same_domain_name && m.postscript_strategy === 'keep') return 'Pure passthrough';
  if (m.same_domain_name && m.postscript_strategy === 'override') {
    return `Same domain, new postscript (${src} → ${dst})`;
  }
  if (!m.same_domain_name && m.postscript_strategy === 'keep') {
    return 'Domain rewrite, postscript follows';
  }
  return `Domain + postscript rewrite (${src} → ${dst})`;
}

function BulkActionBar({
  count,
  onMigrate,
  onClear,
}: {
  count: number;
  onMigrate: () => void;
  onClear: () => void;
}) {
  return (
    <div className="bg-background border-primary/40 sticky bottom-4 mt-6 flex items-center justify-between gap-4 rounded-lg border-2 p-3 shadow-lg">
      <div className="text-sm">
        <span className="font-semibold">{count}</span> mapping{count === 1 ? '' : 's'} selected
      </div>
      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" onClick={onClear}>
          Clear
        </Button>
        <Button variant="default" size="sm" onClick={onMigrate}>
          <Play />
          Migrate selected
        </Button>
      </div>
    </div>
  );
}

function MappingRow({
  mapping,
  selected,
  onToggleSelected,
  onDeleteRequest,
  onMigrateRequest,
}: {
  mapping: DomainMapping;
  selected: boolean;
  onToggleSelected: () => void;
  onDeleteRequest: () => void;
  onMigrateRequest: () => void;
}) {
  return (
    <Card
      className={`hover:border-primary/30 transition-all duration-200 hover:-translate-y-0.5 hover:shadow-lg active:translate-y-0 ${selected ? 'border-primary/60 bg-primary/5' : ''}`}
    >
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-4">
          <div className="flex min-w-0 items-start gap-3">
            <input
              type="checkbox"
              checked={selected}
              onChange={onToggleSelected}
              aria-label={`Select ${mapping.source_domain}`}
              className="mt-1.5 h-4 w-4 shrink-0 cursor-pointer"
            />
            <div className="min-w-0">
              <h3 className="text-foreground font-mono text-lg break-all">
                {mapping.source_domain} → {mapping.destination_domain}
              </h3>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <Badge variant={modeBadgeVariant(mapping)}>{modeLabel(mapping)}</Badge>
                {mapping.last_migrated_at ? (
                  <Badge variant="success" className="gap-1">
                    <CheckCircle2 className="h-3 w-3" />
                    Migrated {formatMigratedAt(mapping.last_migrated_at)}
                  </Badge>
                ) : (
                  <Badge variant="outline" className="text-muted-foreground gap-1">
                    <Clock className="h-3 w-3" />
                    Not yet migrated
                  </Badge>
                )}
              </div>
              {mapping.notes && (
                <p className="text-muted-foreground mt-2 text-xs italic">{mapping.notes}</p>
              )}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Button variant="default" size="sm" onClick={onMigrateRequest}>
              <Play />
              Migrate
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link to={`/mappings/${mapping.id}/runs`}>Runs</Link>
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link to={`/mappings/${mapping.id}/edit`}>Edit</Link>
            </Button>
            <Button variant="destructive" size="sm" onClick={onDeleteRequest}>
              <Trash2 />
              Delete
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
