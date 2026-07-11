/**
 * NetInsights — Users page.
 *
 * Live list of users on a NetSapiens domain (compact schema) with an
 * inline edit form for the allowed editable fields. Credential + domain
 * are chosen via the shared OfficePicker; data only loads once both are
 * set.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Loader2, Pencil } from 'lucide-react';
import { useCallback, useState } from 'react';

import { listUsers, type OfficeUser, updateUser, type UserUpdate } from '../api/officeManager';
import { useAuth } from '../auth/useAuth';
import { OfficePicker } from '../components/OfficePicker';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';

export function UsersPage() {
  const { getAccessTokenSilently } = useAuth();
  const [credentialId, setCredentialId] = useState('');
  const [domain, setDomain] = useState('');
  const [editing, setEditing] = useState<OfficeUser | null>(null);

  const enabled = Boolean(credentialId && domain.trim());

  const usersQuery = useQuery<OfficeUser[], Error>({
    queryKey: ['office-users', credentialId, domain],
    queryFn: () => listUsers(getAccessTokenSilently, credentialId, domain.trim()),
    enabled,
  });

  return (
    <div className="mx-auto max-w-5xl">
      <h1 className="text-3xl font-bold tracking-tight">Users</h1>
      <p className="text-muted-foreground mt-2">
        Live user directory for a NetSapiens domain. Pick a credential and enter a domain to view
        and edit users.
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
          {usersQuery.isLoading && <TableSkeleton />}
          {usersQuery.isError && (
            <Alert variant="destructive">
              <AlertCircle />
              <AlertTitle>Couldn't load users</AlertTitle>
              <AlertDescription className="font-mono text-xs">
                {usersQuery.error.message}
              </AlertDescription>
            </Alert>
          )}
          {usersQuery.data && usersQuery.data.length === 0 && (
            <Card>
              <CardContent className="p-8 text-center">
                <p className="text-muted-foreground text-sm">No users found on this domain.</p>
              </CardContent>
            </Card>
          )}
          {usersQuery.data && usersQuery.data.length > 0 && (
            <Card>
              <CardContent className="p-0">
                <table className="w-full text-sm">
                  <thead className="text-muted-foreground border-b text-left">
                    <tr>
                      <th className="p-3 font-medium">Ext</th>
                      <th className="p-3 font-medium">Name</th>
                      <th className="p-3 font-medium">Email</th>
                      <th className="p-3 font-medium">Department</th>
                      <th className="p-3 font-medium">Recording</th>
                      <th className="p-3" />
                    </tr>
                  </thead>
                  <tbody>
                    {usersQuery.data.map((u) => (
                      <tr key={u.extension} className="border-b last:border-0">
                        <td className="p-3 font-mono">{u.extension}</td>
                        <td className="p-3">{u.name ?? '—'}</td>
                        <td className="p-3">{u.email ?? '—'}</td>
                        <td className="p-3">{u.department ?? '—'}</td>
                        <td className="p-3">
                          {u.recording_enabled === null
                            ? '—'
                            : u.recording_enabled
                              ? 'On'
                              : 'Off'}
                        </td>
                        <td className="p-3 text-right">
                          <Button variant="outline" size="sm" onClick={() => setEditing(u)}>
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
        <EditUserForm
          credentialId={credentialId}
          domain={domain.trim()}
          user={editing}
          onClose={() => setEditing(null)}
        />
      )}
    </div>
  );
}

function EditUserForm({
  credentialId,
  domain,
  user,
  onClose,
}: {
  credentialId: string;
  domain: string;
  user: OfficeUser;
  onClose: () => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const initialName = (user.name ?? '').split(' ');
  const [firstName, setFirstName] = useState(initialName[0] ?? '');
  const [lastName, setLastName] = useState(initialName.slice(1).join(' '));
  const [email, setEmail] = useState(user.email ?? '');
  const [department, setDepartment] = useState(user.department ?? '');
  const [error, setError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: (body: UserUpdate) =>
      updateUser(getAccessTokenSilently, credentialId, domain, user.extension, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['office-users', credentialId, domain] });
      onClose();
    },
    onError: (err: Error) => setError(err.message),
  });

  const handleSave = useCallback(() => {
    setError(null);
    mutation.mutate({
      name_first_name: firstName.trim() || null,
      name_last_name: lastName.trim() || null,
      email: email.trim() || null,
      department: department.trim() || null,
    });
  }, [firstName, lastName, email, department, mutation]);

  return (
    <Card className="mt-6 border-primary/40">
      <CardContent className="p-5">
        <h2 className="font-semibold">
          Edit user <span className="font-mono">{user.extension}</span>
        </h2>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="edit-first">First name</Label>
            <Input
              id="edit-first"
              className="mt-1"
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="edit-last">Last name</Label>
            <Input
              id="edit-last"
              className="mt-1"
              value={lastName}
              onChange={(e) => setLastName(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="edit-email">Email</Label>
            <Input
              id="edit-email"
              className="mt-1"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="edit-dept">Department</Label>
            <Input
              id="edit-dept"
              className="mt-1"
              value={department}
              onChange={(e) => setDepartment(e.target.value)}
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
