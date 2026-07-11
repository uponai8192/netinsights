/**
 * NetInsights — Call Queues page.
 *
 * Live list of call queues on a NetSapiens domain with an inline edit
 * form for the allowed editable fields (description, wait timeout,
 * agent dispatch timeout). Credential + domain via OfficePicker.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Loader2, Pencil } from 'lucide-react';
import { useCallback, useState } from 'react';

import {
  type CallQueueUpdate,
  listCallQueues,
  type OfficeCallQueue,
  updateCallQueue,
} from '../api/officeManager';
import { useAuth } from '../auth/useAuth';
import { OfficePicker } from '../components/OfficePicker';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';

export function CallQueuesPage() {
  const { getAccessTokenSilently } = useAuth();
  const [credentialId, setCredentialId] = useState('');
  const [domain, setDomain] = useState('');
  const [editing, setEditing] = useState<OfficeCallQueue | null>(null);

  const enabled = Boolean(credentialId && domain.trim());

  const queuesQuery = useQuery<OfficeCallQueue[], Error>({
    queryKey: ['office-call-queues', credentialId, domain],
    queryFn: () => listCallQueues(getAccessTokenSilently, credentialId, domain.trim()),
    enabled,
  });

  return (
    <div className="mx-auto max-w-5xl">
      <h1 className="text-3xl font-bold tracking-tight">Call queues</h1>
      <p className="text-muted-foreground mt-2">
        Live call-queue directory for a NetSapiens domain. Pick a credential and enter a domain to
        view and edit queues.
      </p>

      <OfficePicker
        credentialId={credentialId}
        domain={domain}
        onCredentialChange={(v) => {
          setCredentialId(v);
          setEditing(null);
        }}
        onDomainChange={(v) => {
          setDomain(v);
          setEditing(null);
        }}
      />

      {enabled && (
        <div className="mt-6">
          {queuesQuery.isLoading && <TableSkeleton />}
          {queuesQuery.isError && (
            <Alert variant="destructive">
              <AlertCircle />
              <AlertTitle>Couldn't load call queues</AlertTitle>
              <AlertDescription className="font-mono text-xs">
                {queuesQuery.error.message}
              </AlertDescription>
            </Alert>
          )}
          {queuesQuery.data && queuesQuery.data.length === 0 && (
            <Card>
              <CardContent className="p-8 text-center">
                <p className="text-muted-foreground text-sm">No call queues found on this domain.</p>
              </CardContent>
            </Card>
          )}
          {queuesQuery.data && queuesQuery.data.length > 0 && (
            <Card>
              <CardContent className="p-0">
                <table className="w-full text-sm">
                  <thead className="text-muted-foreground border-b text-left">
                    <tr>
                      <th className="p-3 font-medium">Ext</th>
                      <th className="p-3 font-medium">Description</th>
                      <th className="p-3 font-medium">Dispatch</th>
                      <th className="p-3 font-medium">Max wait (min)</th>
                      <th className="p-3 font-medium">Recording</th>
                      <th className="p-3" />
                    </tr>
                  </thead>
                  <tbody>
                    {queuesQuery.data.map((q) => (
                      <tr key={q.extension} className="border-b last:border-0">
                        <td className="p-3 font-mono">{q.extension}</td>
                        <td className="p-3">{q.description ?? '—'}</td>
                        <td className="p-3">{q.dispatch_type ?? '—'}</td>
                        <td className="p-3">{q.max_wait_timeout_minutes ?? '—'}</td>
                        <td className="p-3">
                          {q.recording_enabled === null
                            ? '—'
                            : q.recording_enabled
                              ? 'On'
                              : 'Off'}
                        </td>
                        <td className="p-3 text-right">
                          <Button variant="outline" size="sm" onClick={() => setEditing(q)}>
                            <Pencil className="mr-1 h-3 w-3" />
                            Edit
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {editing && (
        <EditQueueForm
          credentialId={credentialId}
          domain={domain.trim()}
          queue={editing}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}

function EditQueueForm({
  credentialId,
  domain,
  queue,
  onClose,
}: {
  credentialId: string;
  domain: string;
  queue: OfficeCallQueue;
  onClose: () => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [description, setDescription] = useState(queue.description ?? '');
  const [maxWait, setMaxWait] = useState(
    queue.max_wait_timeout_minutes != null ? String(queue.max_wait_timeout_minutes) : '',
  );
  const [error, setError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: (body: CallQueueUpdate) =>
      updateCallQueue(getAccessTokenSilently, credentialId, domain, queue.extension, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ['office-call-queues', credentialId, domain],
      });
      onClose();
    },
    onError: (err: Error) => setError(err.message),
  });

  const handleSave = useCallback(() => {
    setError(null);
    const body: CallQueueUpdate = { description: description.trim() || null };
    const trimmed = maxWait.trim();
    if (trimmed !== '') {
      const n = Number(trimmed);
      if (!Number.isFinite(n) || n < 0) {
        setError('Max wait must be a non-negative number.');
        return;
      }
      body.max_wait_timeout_minutes = n;
    }
    mutation.mutate(body);
  }, [description, maxWait, mutation]);

  return (
    <Card className="mt-6 border-primary/40">
      <CardContent className="p-5">
        <h2 className="font-semibold">
          Edit queue <span className="font-mono">{queue.extension}</span>
        </h2>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Label htmlFor="edit-desc">Description</Label>
            <Input
              id="edit-desc"
              className="mt-1"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="edit-maxwait">Max wait timeout (minutes)</Label>
            <Input
              id="edit-maxwait"
              className="mt-1"
              inputMode="numeric"
              value={maxWait}
              onChange={(e) => setMaxWait(e.target.value)}
            />
          </div>
        </div>

        {error && (
          <Alert variant="destructive" className="mt-4">
            <AlertCircle />
            <AlertDescription className="font-mono text-xs">{error}</AlertDescription>
          </Alert>
        )}

        <div className="mt-4 flex gap-2">
          <Button onClick={handleSave} disabled={mutation.isPending}>
            {mutation.isPending && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
            Save
          </Button>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function TableSkeleton() {
  return (
    <Card>
      <CardContent className="space-y-2 p-4">
        {[0, 1, 2, 3, 4].map((i) => (
          <Skeleton key={i} className="h-6 w-full" />
        ))}
      </CardContent>
    </Card>
  );
}
