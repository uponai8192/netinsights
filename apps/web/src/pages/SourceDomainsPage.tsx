/**
 * Phase 2-vi.2 / 2-vi.2b / 2-vi.3 — Source-domain picker, default-mapping
 * editor, and capture trigger.
 *
 * Three concerns layered on one page:
 *
 *  1. Source-domain discovery (2-vi.2): pick a source credential, see
 *     every domain it can enumerate (a reseller credential enumerates
 *     all child domains). Client-side filter — 602 rows is well within
 *     "render-all + filter" territory.
 *
 *  2. Default mapping rule (2-vi.2b): set ONE rule that applies to
 *     every domain under this credential. Eliminates the 602-domain
 *     manual-mapping problem for the common bulk-reseller migration
 *     where every domain follows the same scheme. Per-domain overrides
 *     remain available via the Configure / Edit mapping flow.
 *
 *  3. Capture trigger (2-vi.3): per-row Capture button POSTs to
 *     capture-mapping (resolves or creates the mapping row from the
 *     default) then POSTs to preflight-runs, polls until terminal, and
 *     shows the entity-count summary + first few warnings inline.
 *
 * Per-row capture state lives in a Map keyed by source_domain. Polling
 * is a simple setTimeout loop guarded by a cancelled ref — TanStack
 * Query's refetchInterval would also work but the imperative loop is
 * easier to reason about for short-lived per-action progress.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  Clock,
  FileCheck2,
  Globe,
  Loader2,
  Pencil,
  Play,
  Search,
  XCircle,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';

import {
  type Credential,
  type DefaultMapping,
  type DefaultMappingUpdate,
  getDefaultMapping,
  listCredentials,
  setDefaultMapping,
} from '../api/credentials';
import { type DomainMapping, listMappings } from '../api/domainMappings';
import {
  getPreflightRun,
  isTerminalStatus,
  type PreflightRunDetail,
  type PreflightStatus,
  startPreflightRun,
} from '../api/preflightRuns';
import { captureMapping, type SourceDomain, listSourceDomains } from '../api/sourceDomains';
import { useAuth } from '../auth/useAuth';
import { FormCallout } from '../components/FormCallout';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../components/ui/select';
import { Skeleton } from '../components/ui/skeleton';

// ----- per-row capture state machine -----------------------------------------

type CaptureState =
  | { kind: 'idle' }
  | { kind: 'starting' }
  | { kind: 'polling'; runId: string; status: PreflightStatus }
  | { kind: 'completed'; result: PreflightRunDetail }
  | { kind: 'failed'; message: string };

const POLL_INTERVAL_MS = 2000;

// ----- main page -------------------------------------------------------------

export function SourceDomainsPage() {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [credentialId, setCredentialId] = useState<string>('');
  const [search, setSearch] = useState('');
  const [captureStates, setCaptureStates] = useState<Map<string, CaptureState>>(new Map());
  const [selectedDomains, setSelectedDomains] = useState<Set<string>>(new Set());

  // Polling cancellation: when the user changes credential or unmounts,
  // in-flight pollers shouldn't keep firing setState on the unmounted tree.
  const cancelledRef = useRef(false);
  useEffect(() => {
    cancelledRef.current = false;
    return () => {
      cancelledRef.current = true;
    };
  }, []);

  const credentialsQuery = useQuery<Credential[], Error>({
    queryKey: ['credentials'],
    queryFn: () => listCredentials(getAccessTokenSilently),
  });
  const sourceCredentials = useMemo(
    () => (credentialsQuery.data ?? []).filter((c) => c.role === 'source'),
    [credentialsQuery.data],
  );
  const destinationCredentials = useMemo(
    () => (credentialsQuery.data ?? []).filter((c) => c.role === 'destination'),
    [credentialsQuery.data],
  );

  const mappingsQuery = useQuery<DomainMapping[], Error>({
    queryKey: ['mappings'],
    queryFn: () => listMappings(getAccessTokenSilently),
  });
  const mappingByDomain = useMemo(() => {
    const m = new Map<string, DomainMapping>();
    for (const map of mappingsQuery.data ?? []) m.set(map.source_domain, map);
    return m;
  }, [mappingsQuery.data]);

  const defaultMappingQuery = useQuery<DefaultMapping, Error>({
    queryKey: ['default-mapping', credentialId],
    queryFn: () => getDefaultMapping(getAccessTokenSilently, credentialId),
    enabled: !!credentialId,
  });

  const domainsQuery = useQuery<SourceDomain[], Error>({
    queryKey: ['source-domains', credentialId],
    queryFn: () => listSourceDomains(getAccessTokenSilently, credentialId),
    enabled: !!credentialId,
  });

  const filtered = useMemo<SourceDomain[]>(() => {
    const all = domainsQuery.data ?? [];
    const needle = search.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (d) =>
        d.domain.toLowerCase().includes(needle) ||
        (d.description ?? '').toLowerCase().includes(needle),
    );
  }, [domainsQuery.data, search]);

  // Switching credential clears per-row capture state — the rows
  // displayed are about to change wholesale and lingering state would
  // be misleading. Handled in the change handler instead of useEffect
  // to satisfy the react-hooks/set-state-in-effect lint rule (which
  // flags cascading renders from effect-driven setState).
  const handleCredentialChange = useCallback((next: string) => {
    setCredentialId(next);
    setCaptureStates(new Map());
    setSelectedDomains(new Set());
  }, []);

  const setRowState = useCallback((domain: string, next: CaptureState) => {
    setCaptureStates((prev) => {
      const m = new Map(prev);
      m.set(domain, next);
      return m;
    });
  }, []);

  const toggleSelected = useCallback((domainName: string) => {
    setSelectedDomains((prev) => {
      const next = new Set(prev);
      if (next.has(domainName)) next.delete(domainName);
      else next.add(domainName);
      return next;
    });
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedDomains(new Set());
  }, []);

  const handleCapture = useCallback(
    async (domain: SourceDomain) => {
      if (!credentialId) return;
      setRowState(domain.domain, { kind: 'starting' });
      try {
        const captured = await captureMapping(getAccessTokenSilently, credentialId, domain.domain);
        // Newly-materialized rows aren't in the mappings list cache yet;
        // invalidate so the existing-mapping badge appears on subsequent
        // visits without a full refresh.
        if (captured.created) {
          void queryClient.invalidateQueries({ queryKey: ['mappings'] });
        }
        const accepted = await startPreflightRun(getAccessTokenSilently, captured.mapping_id);
        setRowState(domain.domain, {
          kind: 'polling',
          runId: accepted.run_id,
          status: accepted.status,
        });

        // Poll loop. Bails on cancel ref (credential switch / unmount).
        for (;;) {
          if (cancelledRef.current) return;
          await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
          if (cancelledRef.current) return;
          const detail = await getPreflightRun(getAccessTokenSilently, accepted.run_id);
          if (cancelledRef.current) return;
          if (isTerminalStatus(detail.status)) {
            setRowState(domain.domain, { kind: 'completed', result: detail });
            return;
          }
          setRowState(domain.domain, {
            kind: 'polling',
            runId: accepted.run_id,
            status: detail.status,
          });
        }
      } catch (err) {
        if (cancelledRef.current) return;
        const message = err instanceof Error ? err.message : String(err);
        setRowState(domain.domain, { kind: 'failed', message });
      }
    },
    [credentialId, getAccessTokenSilently, queryClient, setRowState],
  );

  // Fire-and-forget every selected domain through handleCapture. The
  // per-row poll loops run independently in the browser; the heavy
  // work (the actual NetSapiens read pass) is in Celery, where Task 4
  // caps worker concurrency so a select-all on 600 domains doesn't
  // hammer the source platform. Selection clears so the bulk-action
  // bar collapses and the operator sees per-row badge progress.
  const handleBulkCapture = useCallback(() => {
    const filteredSelectedDomains = (domainsQuery.data ?? []).filter((d) =>
      selectedDomains.has(d.domain),
    );
    for (const d of filteredSelectedDomains) {
      void handleCapture(d);
    }
    clearSelection();
  }, [domainsQuery.data, selectedDomains, handleCapture, clearSelection]);

  // Header-checkbox state: "all filtered selected" if every visible row
  // is in selectedDomains; "some" if a strict non-empty subset; else
  // "none". Drives the indeterminate visual + click semantics.
  const filteredAllSelected = useMemo(() => {
    if (filtered.length === 0) return false;
    return filtered.every((d) => selectedDomains.has(d.domain));
  }, [filtered, selectedDomains]);

  const toggleSelectAllFiltered = useCallback(() => {
    setSelectedDomains((prev) => {
      const next = new Set(prev);
      if (filteredAllSelected) {
        for (const d of filtered) next.delete(d.domain);
      } else {
        for (const d of filtered) next.add(d.domain);
      }
      return next;
    });
  }, [filtered, filteredAllSelected]);

  return (
    <div className="mx-auto max-w-4xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Source domains</h1>
      </div>
      <p className="text-muted-foreground mt-2">
        Pick a source credential and the list shows every domain that credential can see. Set a
        default mapping rule once to capture all domains without per-domain setup, or configure
        domains individually.
      </p>

      <div className="mt-6">
        <FormCallout title="What this is" storageKey="source-domains-page-callout-dismissed">
          A reseller-scoped credential (e.g., a reseller user on the source platform) enumerates
          every child domain it administers. A domain-scoped credential returns a single entry.
          Domain names come live from the source platform, so this list is always up to date.
        </FormCallout>
      </div>

      <Card className="mt-6">
        <CardContent className="p-5">
          <Label htmlFor="source-credential">Source credential</Label>
          {credentialsQuery.isLoading ? (
            <Skeleton className="mt-2 h-9 w-full" />
          ) : sourceCredentials.length === 0 ? (
            <EmptyCredentials />
          ) : (
            <Select value={credentialId} onValueChange={handleCredentialChange}>
              <SelectTrigger id="source-credential" className="mt-2">
                <SelectValue placeholder="Choose a source credential" />
              </SelectTrigger>
              <SelectContent>
                {sourceCredentials.map((c) => (
                  <SelectItem key={c.id} value={c.id}>
                    {c.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </CardContent>
      </Card>

      {credentialId && (
        <DefaultMappingPanel
          credentialId={credentialId}
          defaultMapping={defaultMappingQuery.data}
          isLoading={defaultMappingQuery.isLoading}
          destinationCredentials={destinationCredentials}
        />
      )}

      {credentialId && (
        <>
          <div className="mt-6 flex items-center gap-3">
            <div className="relative flex-1">
              <Search
                className="text-muted-foreground absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2"
                aria-hidden="true"
              />
              <Input
                type="search"
                placeholder="Filter domains by name or description…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                aria-label="Filter source domains"
                className="pl-9"
              />
            </div>
            {domainsQuery.data && (
              <p className="text-muted-foreground text-sm whitespace-nowrap">
                {filtered.length === domainsQuery.data.length
                  ? `${filtered.length} domains`
                  : `${filtered.length} of ${domainsQuery.data.length}`}
              </p>
            )}
          </div>

          {filtered.length > 0 && (
            <div className="mt-3 flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                id="select-all-filtered"
                checked={filteredAllSelected}
                onChange={toggleSelectAllFiltered}
                aria-label="Select all filtered domains"
                className="h-4 w-4 cursor-pointer"
              />
              <label htmlFor="select-all-filtered" className="text-muted-foreground cursor-pointer">
                {filteredAllSelected
                  ? `Deselect all ${filtered.length} filtered`
                  : `Select all ${filtered.length} filtered`}
              </label>
            </div>
          )}

          <div className="mt-4 space-y-2">
            {domainsQuery.isLoading && <DomainsLoadingSkeleton />}
            {domainsQuery.isError && (
              <ErrorCard
                message={domainsQuery.error.message}
                onRetry={() => void domainsQuery.refetch()}
              />
            )}
            {domainsQuery.data && filtered.length === 0 && (
              <EmptyDomains hasSearch={Boolean(search.trim())} />
            )}
            {filtered.map((d) => (
              <DomainRow
                key={d.domain}
                domain={d}
                mapping={mappingByDomain.get(d.domain)}
                mappingsLoading={mappingsQuery.isLoading}
                defaultConfigured={defaultMappingQuery.data?.is_configured ?? false}
                captureState={captureStates.get(d.domain) ?? { kind: 'idle' }}
                selected={selectedDomains.has(d.domain)}
                onToggleSelected={() => toggleSelected(d.domain)}
                onCapture={() => void handleCapture(d)}
              />
            ))}
          </div>

          {selectedDomains.size > 0 && (
            <BulkCaptureBar
              count={selectedDomains.size}
              onCapture={handleBulkCapture}
              onClear={clearSelection}
            />
          )}
        </>
      )}
    </div>
  );
}

function BulkCaptureBar({
  count,
  onCapture,
  onClear,
}: {
  count: number;
  onCapture: () => void;
  onClear: () => void;
}) {
  return (
    <div className="bg-background border-primary/40 sticky bottom-4 mt-6 flex items-center justify-between gap-4 rounded-lg border-2 p-3 shadow-lg">
      <div className="text-sm">
        <span className="font-semibold">{count}</span> domain{count === 1 ? '' : 's'} selected
      </div>
      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" onClick={onClear}>
          Clear
        </Button>
        <Button variant="default" size="sm" onClick={onCapture}>
          Capture selected
        </Button>
      </div>
    </div>
  );
}

// ----- default-mapping editor ------------------------------------------------

function DefaultMappingPanel({
  credentialId,
  defaultMapping,
  isLoading,
  destinationCredentials,
}: {
  credentialId: string;
  defaultMapping: DefaultMapping | undefined;
  isLoading: boolean;
  destinationCredentials: Credential[];
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [strategy, setStrategy] = useState<'keep' | 'override'>('keep');
  const [destinationPostscript, setDestinationPostscript] = useState('');
  const [sourcePostscript, setSourcePostscript] = useState('');
  // 'unlinked' is the empty-string sentinel for "no destination credential
  // yet" — Radix Select can't have an item with value="", so we map both
  // ways at the boundary.
  const [destCredId, setDestCredId] = useState<string>('unlinked');
  const [error, setError] = useState<string | null>(null);

  // Seed the form from the latest server state at the moment the user
  // opens the editor — not in a useEffect on defaultMapping. The
  // effect-driven approach (a) cascades renders the lint rule rejects,
  // and (b) clobbers in-progress user input if the query refetches.
  const openEditor = useCallback(() => {
    setStrategy(defaultMapping?.postscript_strategy ?? 'keep');
    setDestinationPostscript(defaultMapping?.destination_postscript ?? '');
    setSourcePostscript(defaultMapping?.source_postscript ?? '');
    setDestCredId(defaultMapping?.destination_credential_id ?? 'unlinked');
    setError(null);
    setEditing(true);
  }, [defaultMapping]);

  const mutation = useMutation({
    mutationFn: (body: DefaultMappingUpdate) =>
      setDefaultMapping(getAccessTokenSilently, credentialId, body),
    onSuccess: () => {
      setEditing(false);
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ['default-mapping', credentialId] });
    },
    onError: (err: Error) => {
      setError(err.message);
    },
  });

  const handleSave = () => {
    if (strategy === 'override' && !destinationPostscript.trim()) {
      setError('Destination postscript is required when strategy is override.');
      return;
    }
    mutation.mutate({
      destination_credential_id: destCredId === 'unlinked' ? null : destCredId,
      same_domain_name: true,
      postscript_strategy: strategy,
      destination_postscript: strategy === 'override' ? destinationPostscript.trim() : null,
      source_postscript:
        strategy === 'override' && sourcePostscript.trim() ? sourcePostscript.trim() : null,
    });
  };

  return (
    <Card className="mt-6" data-testid="default-mapping-panel">
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 className="font-semibold">Default mapping rule</h2>
            <p className="text-muted-foreground mt-1 text-sm">
              Applied to every domain visible under this credential that doesn't have its own
              mapping. Domain names are preserved 1:1.
            </p>
          </div>
          {!editing && !isLoading && (
            <Button variant="outline" size="sm" onClick={openEditor}>
              <Pencil className="mr-1 h-3 w-3" />
              {defaultMapping?.is_configured ? 'Edit' : 'Set rule'}
            </Button>
          )}
        </div>

        {isLoading ? (
          <Skeleton className="mt-3 h-5 w-64" />
        ) : !editing ? (
          <DefaultMappingSummary
            defaultMapping={defaultMapping}
            destinationCredentials={destinationCredentials}
          />
        ) : (
          <div className="mt-4 space-y-4">
            <div>
              <Label>Postscript handling</Label>
              <div className="mt-2 flex flex-col gap-2">
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="radio"
                    name="strategy"
                    value="keep"
                    checked={strategy === 'keep'}
                    onChange={() => setStrategy('keep')}
                    className="mt-1"
                  />
                  <span>
                    <span className="font-medium">Keep</span> — copy the source postscript as-is to
                    the destination.
                  </span>
                </label>
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="radio"
                    name="strategy"
                    value="override"
                    checked={strategy === 'override'}
                    onChange={() => setStrategy('override')}
                    className="mt-1"
                  />
                  <span>
                    <span className="font-medium">Override</span> — apply a single replacement
                    postscript on every domain.
                  </span>
                </label>
              </div>
            </div>

            {strategy === 'override' && (
              <>
                <div>
                  <Label htmlFor="dest-postscript">Destination postscript</Label>
                  <Input
                    id="dest-postscript"
                    value={destinationPostscript}
                    onChange={(e) => setDestinationPostscript(e.target.value)}
                    placeholder=".newportal"
                    className="mt-1"
                  />
                </div>
                <div>
                  <Label htmlFor="src-postscript">Source postscript to strip (optional)</Label>
                  <Input
                    id="src-postscript"
                    value={sourcePostscript}
                    onChange={(e) => setSourcePostscript(e.target.value)}
                    placeholder=".mv"
                    className="mt-1 font-mono"
                  />
                  <p className="text-muted-foreground mt-1 text-xs">
                    If your source domains end with a postscript that should be removed before
                    appending the destination postscript (e.g.{' '}
                    <span className="font-mono">acme.com.mv → acme.com.myvoip</span>), enter it
                    here. Leave blank to just append (e.g.{' '}
                    <span className="font-mono">acme.com → acme.com.myvoip</span>).
                  </p>
                </div>
              </>
            )}

            <div>
              <Label htmlFor="dest-credential">Destination credential (optional)</Label>
              <Select value={destCredId} onValueChange={setDestCredId}>
                <SelectTrigger id="dest-credential" className="mt-1">
                  <SelectValue placeholder="Choose a destination credential" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="unlinked">— None (set later) —</SelectItem>
                  {destinationCredentials.map((c) => (
                    <SelectItem key={c.id} value={c.id}>
                      {c.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-muted-foreground mt-1 text-xs">
                Required at dry-run / commit time but not for preflight.
              </p>
            </div>

            {error && (
              <Alert variant="destructive">
                <AlertCircle />
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            )}

            <div className="flex gap-2">
              <Button onClick={handleSave} disabled={mutation.isPending}>
                {mutation.isPending && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
                Save
              </Button>
              <Button variant="outline" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function DefaultMappingSummary({
  defaultMapping,
  destinationCredentials,
}: {
  defaultMapping: DefaultMapping | undefined;
  destinationCredentials: Credential[];
}) {
  if (!defaultMapping?.is_configured) {
    return (
      <p className="text-muted-foreground mt-3 text-sm italic">
        Not set — domains must be configured individually before capture.
      </p>
    );
  }
  const dest =
    defaultMapping.destination_credential_id !== null
      ? destinationCredentials.find((c) => c.id === defaultMapping.destination_credential_id)
      : null;
  return (
    <div className="mt-3 space-y-1 text-sm">
      <div>
        <span className="text-muted-foreground">Strategy:</span>{' '}
        <span className="font-medium">
          {defaultMapping.postscript_strategy === 'keep'
            ? 'Keep postscript'
            : 'Override postscript'}
        </span>
      </div>
      {defaultMapping.postscript_strategy === 'override' && (
        <>
          <div>
            <span className="text-muted-foreground">Destination postscript:</span>{' '}
            <span className="font-mono">{defaultMapping.destination_postscript}</span>
          </div>
          {defaultMapping.source_postscript && (
            <div>
              <span className="text-muted-foreground">Source postscript to strip:</span>{' '}
              <span className="font-mono">{defaultMapping.source_postscript}</span>
            </div>
          )}
        </>
      )}
      <div>
        <span className="text-muted-foreground">Destination credential:</span>{' '}
        {dest ? (
          <span className="font-medium">{dest.label}</span>
        ) : (
          <span className="text-muted-foreground italic">(unset — set before commit)</span>
        )}
      </div>
    </div>
  );
}

// ----- domain row ------------------------------------------------------------

function DomainRow({
  domain,
  mapping,
  mappingsLoading,
  defaultConfigured,
  captureState,
  selected,
  onToggleSelected,
  onCapture,
}: {
  domain: SourceDomain;
  mapping: DomainMapping | undefined;
  mappingsLoading: boolean;
  defaultConfigured: boolean;
  captureState: CaptureState;
  selected: boolean;
  onToggleSelected: () => void;
  onCapture: () => void;
}) {
  // Capture is available when (a) an explicit mapping exists OR (b) the
  // default rule is configured. The two paths converge inside
  // capture-mapping: existing rows are returned as-is, new rows are
  // synthesized from the default.
  const captureAvailable = Boolean(mapping) || defaultConfigured;
  const inFlight = captureState.kind === 'starting' || captureState.kind === 'polling';
  return (
    <Card
      className={`${
        mapping || defaultConfigured
          ? 'hover:border-primary/30 transition-all duration-200 hover:-translate-y-0.5 hover:shadow-md active:translate-y-0'
          : 'border-dashed'
      } ${selected ? 'border-primary/60 bg-primary/5' : ''}`}
      data-testid="source-domain-row"
      data-domain={domain.domain}
    >
      <CardContent className="p-4">
        <div className="flex items-center justify-between gap-4">
          <div className="flex min-w-0 items-center gap-3">
            {captureAvailable && (
              <input
                type="checkbox"
                checked={selected}
                onChange={onToggleSelected}
                aria-label={`Select ${domain.domain}`}
                className="h-4 w-4 shrink-0 cursor-pointer"
              />
            )}
            <div className="min-w-0">
              <h3 className="text-foreground font-mono text-base break-all">{domain.domain}</h3>
              {domain.description && (
                <p className="text-muted-foreground mt-1 text-sm">{domain.description}</p>
              )}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2" data-testid="row-actions">
            {mappingsLoading ? (
              <Skeleton className="h-6 w-32" />
            ) : mapping ? (
              <Badge variant="secondary">
                <CheckCircle2 className="mr-1 h-3 w-3" />
                Mapped → {mapping.destination_domain}
              </Badge>
            ) : defaultConfigured ? (
              <Badge variant="secondary">
                <CheckCircle2 className="mr-1 h-3 w-3" />
                Ready (default rule)
              </Badge>
            ) : (
              <Badge variant="outline">
                <ArrowLeftRight className="mr-1 h-3 w-3" />
                No mapping
              </Badge>
            )}
            <CaptureStatusBadge domain={domain} />
            {mapping && (
              <Button asChild variant="outline" size="sm">
                <Link to={`/mappings/${mapping.id}/edit`}>Edit</Link>
              </Button>
            )}
            {!mapping && !defaultConfigured && (
              <Button asChild size="sm">
                <Link to="/mappings/new">Configure</Link>
              </Button>
            )}
            {captureAvailable && (
              <Button
                size="sm"
                onClick={onCapture}
                disabled={inFlight}
                data-testid="capture-button"
              >
                {inFlight ? (
                  <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                ) : (
                  <Play className="mr-1 h-3 w-3" />
                )}
                Capture
              </Button>
            )}
          </div>
        </div>
        {captureState.kind !== 'idle' && <CaptureResult state={captureState} />}
      </CardContent>
    </Card>
  );
}

// ----- capture progress / result --------------------------------------------

function CaptureResult({ state }: { state: CaptureState }) {
  if (state.kind === 'starting') {
    return (
      <p className="text-muted-foreground mt-3 flex items-center gap-2 text-sm">
        <Loader2 className="h-3 w-3 animate-spin" />
        Starting capture…
      </p>
    );
  }
  if (state.kind === 'polling') {
    return (
      <p className="text-muted-foreground mt-3 flex items-center gap-2 text-sm">
        <Loader2 className="h-3 w-3 animate-spin" />
        Capture in progress (status: {state.status})…
      </p>
    );
  }
  if (state.kind === 'failed') {
    return (
      <Alert variant="destructive" className="mt-3">
        <XCircle />
        <AlertTitle>Capture failed</AlertTitle>
        <AlertDescription className="font-mono text-xs">{state.message}</AlertDescription>
      </Alert>
    );
  }
  // Narrow explicitly: TS can't carry the parent's "kind !== 'idle'" check
  // across the function boundary, so the remaining union still includes
  // idle (which has no .result field).
  if (state.kind !== 'completed') return null;
  return <CaptureSummary result={state.result} />;
}

function CaptureSummary({ result }: { result: PreflightRunDetail }) {
  if (result.status === 'failed') {
    return (
      <Alert variant="destructive" className="mt-3">
        <XCircle />
        <AlertTitle>Capture run failed</AlertTitle>
        <AlertDescription className="font-mono text-xs">
          {result.error_message ?? 'No error message returned.'}
        </AlertDescription>
      </Alert>
    );
  }
  const counts: [string, number][] = [
    ['Users', result.users.length],
    ['Devices', result.user_devices.length],
    ['Phones', result.phones.length],
    ['Addresses', result.addresses.length],
    ['Time frames', result.time_frames.length],
    ['Phone numbers', result.phone_numbers.length],
    ['Dial rules', result.dial_rules.length],
    ['Answer rules', result.answer_rules.length],
    ['Auto attendants', result.auto_attendants.length],
    ['AA menu nodes', result.auto_attendant_menu_nodes.length],
    ['Call queues', result.call_queues.length],
    ['Queue agents', result.call_queue_agents.length],
  ];
  const warnings = result.warnings;
  return (
    <div className="mt-3 space-y-3 border-t pt-3" data-testid="capture-summary">
      <div className="flex items-center gap-2 text-sm font-medium text-green-700 dark:text-green-400">
        <CheckCircle2 className="h-4 w-4" />
        Captured at {new Date(result.completed_at ?? result.created_at).toLocaleTimeString()}
      </div>
      <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-3">
        {counts
          .filter(([, n]) => n > 0)
          .map(([label, n]) => (
            <div key={label} className="flex items-center justify-between">
              <span className="text-muted-foreground">{label}</span>
              <span className="font-mono font-medium">{n}</span>
            </div>
          ))}
      </div>
      {warnings.length > 0 && (
        <div className="rounded-md border border-amber-200 bg-amber-50 p-3 dark:border-amber-900/40 dark:bg-amber-950/20">
          <div className="flex items-center gap-2 text-sm font-medium text-amber-800 dark:text-amber-300">
            <AlertTriangle className="h-4 w-4" />
            {warnings.length} warning{warnings.length === 1 ? '' : 's'}
          </div>
          <ul className="mt-2 space-y-1 text-xs">
            {warnings.slice(0, 5).map((w, i) => (
              <li key={i} className="font-mono">
                [{w.severity}] {w.warning_code} — {w.message}
              </li>
            ))}
            {warnings.length > 5 && (
              <li className="text-muted-foreground italic">…{warnings.length - 5} more</li>
            )}
          </ul>
        </div>
      )}
    </div>
  );
}

// ----- sub-components --------------------------------------------------------

function EmptyCredentials() {
  return (
    <Alert className="mt-2">
      <AlertCircle />
      <AlertDescription className="flex items-start justify-between gap-3">
        <span>You don't have any source credentials yet. Add one to discover domains.</span>
        <Button asChild variant="outline" size="sm">
          <Link to="/credentials/new">Add credential</Link>
        </Button>
      </AlertDescription>
    </Alert>
  );
}

function DomainsLoadingSkeleton() {
  return (
    <div className="space-y-2" data-testid="source-domains-loading">
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <Card key={i}>
          <CardContent className="p-4">
            <Skeleton className="h-5 w-72" />
            <Skeleton className="mt-2 h-4 w-48" />
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

function CaptureStatusBadge({ domain }: { domain: SourceDomain }) {
  // Render-only — surfaces the latest preflight run's outcome for this
  // source-domain + credential combo. Empty when no preflight has ever
  // run (badge is suppressed so the row isn't visually noisy in fresh
  // tenants).
  const status = domain.latest_preflight_status;
  if (!status) return null;
  const completedAt = domain.latest_preflight_completed_at;
  const when = completedAt ? relativeTimeFromIso(completedAt) : null;
  if (status === 'completed') {
    return (
      <Badge variant="secondary" title={completedAt ? `Captured ${completedAt}` : 'Captured'}>
        <FileCheck2 className="mr-1 h-3 w-3" />
        Captured{when ? ` ${when}` : ''}
      </Badge>
    );
  }
  if (status === 'failed') {
    return (
      <Badge variant="destructive" title="Last preflight failed">
        <XCircle className="mr-1 h-3 w-3" />
        Capture failed
      </Badge>
    );
  }
  // pending / running
  return (
    <Badge variant="outline" title="A preflight is in flight">
      <Clock className="mr-1 h-3 w-3" />
      Capturing…
    </Badge>
  );
}

function relativeTimeFromIso(iso: string): string {
  const then = new Date(iso).getTime();
  const now = Date.now();
  const diffSec = Math.round((now - then) / 1000);
  if (diffSec < 60) return 'just now';
  const diffMin = Math.round(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.round(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.round(diffHr / 24);
  if (diffDay < 30) return `${diffDay}d ago`;
  return new Date(iso).toLocaleDateString();
}

function EmptyDomains({ hasSearch }: { hasSearch: boolean }) {
  if (hasSearch) {
    return (
      <Card data-testid="empty-state-no-matches">
        <CardContent className="p-8 text-center">
          <p className="text-muted-foreground text-sm">No domains match that filter.</p>
        </CardContent>
      </Card>
    );
  }
  return (
    <Card data-testid="empty-state-no-domains">
      <CardContent className="flex flex-col items-center gap-3 p-12 text-center">
        <Globe className="text-muted-foreground h-12 w-12" data-testid="empty-state-icon" />
        <div>
          <h3 className="text-lg font-semibold">No domains visible</h3>
          <p className="text-muted-foreground mt-1 text-sm">
            This credential sees no domains on the source platform.
          </p>
        </div>
      </CardContent>
    </Card>
  );
}

function ErrorCard({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <Alert variant="destructive">
      <AlertCircle />
      <AlertTitle>Couldn't load domains</AlertTitle>
      <AlertDescription className="flex items-start justify-between gap-3">
        <span className="flex-1 font-mono text-xs">{message}</span>
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      </AlertDescription>
    </Alert>
  );
}
