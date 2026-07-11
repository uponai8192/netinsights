import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, CheckCircle2, KeyRound, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';

import {
  CredentialApiError,
  type Credential,
  deleteCredential,
  listCredentials,
  probeCredential,
  type ProbeResult,
} from '../api/credentials';
import { useAuth } from '../auth/useAuth';
import { FormCallout } from '../components/FormCallout';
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
import { relativeTimeFromIso } from '../lib/relativeTime';

type PageBanner =
  | { kind: 'success'; text: string }
  | { kind: 'warning'; text: string; detail?: string }
  | { kind: 'error'; text: string };

export type CreateBannerState =
  | { kind: 'create-success'; label: string }
  | { kind: 'create-warning'; label: string; error: string };

function bannerFromLocation(state: unknown): PageBanner | null {
  if (!state || typeof state !== 'object') return null;
  const inner = (state as { bannerState?: CreateBannerState }).bannerState;
  if (!inner) return null;
  if (inner.kind === 'create-success') {
    return { kind: 'success', text: `Credentials '${inner.label}' saved and validated` };
  }
  return {
    kind: 'warning',
    text: `Credentials '${inner.label}' saved, but validation failed`,
    detail: inner.error,
  };
}

export function CredentialsPage() {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();

  const [banner, setBanner] = useState<PageBanner | null>(() => bannerFromLocation(location.state));
  const [modalCredential, setModalCredential] = useState<Credential | null>(null);

  // Consume location.state once so a refresh doesn't re-show the banner.
  useEffect(() => {
    if (location.state) navigate(location.pathname, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const listQuery = useQuery<Credential[], Error>({
    queryKey: ['credentials'],
    queryFn: () => listCredentials(getAccessTokenSilently),
  });

  const deleteMutation = useMutation<
    void,
    CredentialApiError,
    string,
    { prev: Credential[] | undefined }
  >({
    mutationFn: (id) => deleteCredential(getAccessTokenSilently, id),
    onMutate: async (id) => {
      await queryClient.cancelQueries({ queryKey: ['credentials'] });
      const prev = queryClient.getQueryData<Credential[]>(['credentials']);
      queryClient.setQueryData<Credential[]>(
        ['credentials'],
        (cur) => cur?.filter((c) => c.id !== id) ?? [],
      );
      return { prev };
    },
    onError: (_err, _id, ctx) => {
      if (ctx?.prev) queryClient.setQueryData(['credentials'], ctx.prev);
      setBanner({ kind: 'error', text: 'Delete failed. Try again.' });
    },
    onSettled: () => setModalCredential(null),
  });

  // Closure captures the credential label so the banner gets the right name
  // even after the optimistic update has removed it from the cached list.
  function onConfirmDelete(credential: Credential) {
    deleteMutation.mutate(credential.id, {
      onSuccess: () => {
        setBanner({ kind: 'success', text: `Credentials '${credential.label}' deleted` });
      },
    });
  }

  return (
    <div className="mx-auto max-w-3xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Credentials</h1>
        <Button asChild>
          <Link to="/credentials/new">
            <Plus />
            Add credentials
          </Link>
        </Button>
      </div>
      <p className="text-muted-foreground mt-2">
        Connect your old and new NetSapiens platforms so the migration tool can move your data.
      </p>

      <div className="mt-6">
        <FormCallout title="What goes here" storageKey="credentials-page-callout-dismissed">
          You'll add two credentials — one for your old (source) NetSapiens platform and one for
          your new (destination) platform. The migration tool uses these to read from the old
          platform and write to the new one.
        </FormCallout>
      </div>

      {banner && <Banner banner={banner} onDismiss={() => setBanner(null)} />}

      <div className="mt-8 space-y-3">
        {listQuery.isLoading && <CredentialsLoadingSkeleton />}
        {listQuery.isError && (
          <ErrorCard message={listQuery.error.message} onRetry={() => void listQuery.refetch()} />
        )}
        {listQuery.data && listQuery.data.length === 0 && <EmptyState />}
        {listQuery.data?.map((credential) => (
          <CredentialRow
            key={credential.id}
            credential={credential}
            onProbeBanner={setBanner}
            onDeleteRequest={() => setModalCredential(credential)}
          />
        ))}
      </div>

      <AlertDialog
        open={modalCredential !== null}
        onOpenChange={(open) => {
          if (!open) setModalCredential(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete credentials?</AlertDialogTitle>
            <AlertDialogDescription>
              Delete credentials{' '}
              <span className="text-foreground font-medium">{modalCredential?.label}</span>? This
              cannot be undone. The encrypted secret will be zeroed at deletion; the audit-log entry
              is permanent.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteMutation.isPending}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                if (modalCredential) onConfirmDelete(modalCredential);
              }}
              disabled={deleteMutation.isPending}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {deleteMutation.isPending ? 'Deleting…' : 'Delete'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

// ----- sub-components --------------------------------------------------------

function Banner({ banner, onDismiss }: { banner: PageBanner; onDismiss: () => void }) {
  const variant =
    banner.kind === 'success' ? 'success' : banner.kind === 'warning' ? 'warning' : 'destructive';
  return (
    <Alert variant={variant} className="mt-6">
      {banner.kind === 'success' ? <CheckCircle2 /> : <AlertCircle />}
      <AlertDescription className="flex items-start justify-between gap-4">
        <div className="flex-1">
          <p>{banner.text}</p>
          {'detail' in banner && banner.detail && (
            <p className="mt-1 font-mono text-xs opacity-80">{banner.detail}</p>
          )}
        </div>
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
        <KeyRound className="text-muted-foreground h-12 w-12" data-testid="empty-state-icon" />
        <div>
          <h3 className="text-lg font-semibold">No credentials yet</h3>
          <p className="text-muted-foreground mt-1 text-sm">
            Add credentials for your source and destination platforms to begin a migration.
          </p>
        </div>
        <Button asChild>
          <Link to="/credentials/new">
            <Plus />
            Add credentials
          </Link>
        </Button>
      </CardContent>
    </Card>
  );
}

function CredentialsLoadingSkeleton() {
  return (
    <div className="space-y-3" data-testid="credentials-loading">
      {[0, 1, 2].map((i) => (
        <Card key={i}>
          <CardContent className="p-5">
            <div className="space-y-2">
              <Skeleton className="h-5 w-40" />
              <Skeleton className="h-4 w-64" />
              <Skeleton className="h-4 w-32" />
            </div>
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

function ErrorCard({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <Alert variant="destructive">
      <AlertCircle />
      <AlertTitle>Couldn't load credentials</AlertTitle>
      <AlertDescription className="flex items-start justify-between gap-3">
        <span className="flex-1 font-mono text-xs">{message}</span>
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      </AlertDescription>
    </Alert>
  );
}

function CredentialRow({
  credential,
  onProbeBanner,
  onDeleteRequest,
}: {
  credential: Credential;
  onProbeBanner: (b: PageBanner) => void;
  onDeleteRequest: () => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [inlineProbe, setInlineProbe] = useState<ProbeResult | null>(null);

  const probeMutation = useMutation<ProbeResult, CredentialApiError, void>({
    mutationFn: () => probeCredential(getAccessTokenSilently, credential.id),
    onSuccess: (probe) => {
      setInlineProbe(probe);
      queryClient.setQueryData<Credential[]>(['credentials'], (prev) =>
        prev?.map((c) =>
          c.id === credential.id
            ? {
                ...c,
                // Mirror backend semantics: failed reprobe preserves
                // last_validated_at (last-known-good), success updates it.
                last_validated_at: probe.status === 'ok' ? probe.checked_at : c.last_validated_at,
                last_validation_error: probe.status === 'ok' ? null : probe.error,
              }
            : c,
        ),
      );
    },
    onError: (err) => {
      onProbeBanner({ kind: 'error', text: `Probe failed: ${err.detail}` });
    },
  });

  // Auto-dismiss the inline probe result after 5s.
  useEffect(() => {
    if (!inlineProbe) return;
    const t = setTimeout(() => setInlineProbe(null), 5000);
    return () => clearTimeout(t);
  }, [inlineProbe]);

  return (
    <Card className="hover:border-primary/30 transition-all duration-200 hover:-translate-y-0.5 hover:shadow-lg active:translate-y-0">
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-3">
              <h3 className="text-foreground text-lg font-semibold">{credential.label}</h3>
              <Badge variant={credential.role === 'source' ? 'source' : 'destination'}>
                {credential.role}
              </Badge>
            </div>
            <p className="text-muted-foreground mt-1 font-mono text-sm break-all">
              {credential.base_url}
            </p>
            <ValidationStatus credential={credential} />
            {inlineProbe && <InlineProbeBanner probe={inlineProbe} />}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => probeMutation.mutate()}
              disabled={probeMutation.isPending}
            >
              <RefreshCw />
              {probeMutation.isPending ? 'Probing…' : 'Re-probe'}
            </Button>
            <Button variant="outline" size="sm" asChild>
              <Link to={`/credentials/${credential.id}/edit`}>
                <Pencil />
                Edit
              </Link>
            </Button>
            {credential.role === 'destination' && (
              <Button variant="outline" size="sm" asChild>
                <Link to={`/credentials/${credential.id}/portal-auth`}>
                  <Pencil />
                  Portal auth
                </Link>
              </Button>
            )}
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

function ValidationStatus({ credential }: { credential: Credential }) {
  if (credential.last_validation_error) {
    const truncated =
      credential.last_validation_error.length > 140
        ? credential.last_validation_error.slice(0, 140) + '…'
        : credential.last_validation_error;
    return (
      <p className="text-destructive mt-2 flex items-start gap-2 text-sm">
        <span className="bg-destructive mt-1.5 inline-block h-2 w-2 shrink-0 rounded-full" />
        <span title={credential.last_validation_error}>Failed: {truncated}</span>
      </p>
    );
  }
  if (credential.last_validated_at) {
    return (
      <p className="text-success mt-2 flex items-center gap-2 text-sm">
        <span className="bg-success inline-block h-2 w-2 rounded-full" />
        <span>Validated {relativeTimeFromIso(credential.last_validated_at)}</span>
      </p>
    );
  }
  return (
    <p className="text-muted-foreground mt-2 flex items-center gap-2 text-sm">
      <span className="bg-muted-foreground inline-block h-2 w-2 rounded-full" />
      <span>Never validated</span>
    </p>
  );
}

function InlineProbeBanner({ probe }: { probe: ProbeResult }) {
  if (probe.status === 'ok') {
    return <p className="text-success mt-2 text-xs">✓ Probe succeeded</p>;
  }
  return <p className="text-destructive mt-2 text-xs">✗ Probe failed: {probe.error}</p>;
}
