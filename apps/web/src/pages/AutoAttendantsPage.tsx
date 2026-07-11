/**
 * NetInsights — Auto Attendants page (read-only).
 *
 * Live list of auto-attendant discovery records for a NetSapiens domain.
 * Menu-tree editing is out of scope for this milestone — this view is a
 * read-only inventory.
 */

import { useQuery } from '@tanstack/react-query';
import { AlertCircle } from 'lucide-react';
import { useState } from 'react';

import { listAutoAttendants, type OfficeAutoAttendant } from '../api/officeManager';
import { useAuth } from '../auth/useAuth';
import { OfficePicker } from '../components/OfficePicker';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Card, CardContent } from '../components/ui/card';
import { Skeleton } from '../components/ui/skeleton';

export function AutoAttendantsPage() {
  const { getAccessTokenSilently } = useAuth();
  const [credentialId, setCredentialId] = useState('');
  const [domain, setDomain] = useState('');

  const enabled = Boolean(credentialId && domain.trim());

  const aaQuery = useQuery<OfficeAutoAttendant[], Error>({
    queryKey: ['office-auto-attendants', credentialId, domain],
    queryFn: () => listAutoAttendants(getAccessTokenSilently, credentialId, domain.trim()),
    enabled,
  });

  return (
    <div className="mx-auto max-w-5xl">
      <h1 className="text-3xl font-bold tracking-tight">Auto attendants</h1>
      <p className="text-muted-foreground mt-2">
        Live read-only inventory of auto attendants for a NetSapiens domain.
      </p>

      <OfficePicker
        credentialId={credentialId}
        domain={domain}
        onCredentialChange={setCredentialId}
        onDomainChange={setDomain}
      />

      {enabled && (
        <div className="mt-6">
          {aaQuery.isLoading && (
            <Card>
              <CardContent className="space-y-2 p-4">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-6 w-full" />
                ))}
              </CardContent>
            </Card>
          )}
          {aaQuery.isError && (
            <Alert variant="destructive">
              <AlertCircle />
              <AlertTitle>Couldn't load auto attendants</AlertTitle>
              <AlertDescription className="font-mono text-xs">
                {aaQuery.error.message}
              </AlertDescription>
            </Alert>
          )}
          {aaQuery.data && aaQuery.data.length === 0 && (
            <Card>
              <CardContent className="p-8 text-center">
                <p className="text-muted-foreground text-sm">
                  No auto attendants found on this domain.
                </p>
              </CardContent>
            </Card>
          )}
          {aaQuery.data && aaQuery.data.length > 0 && (
            <Card>
              <CardContent className="p-0">
                <table className="w-full text-sm">
                  <thead className="text-muted-foreground border-b text-left">
                    <tr>
                      <th className="p-3 font-medium">Name</th>
                      <th className="p-3 font-medium">User ext</th>
                      <th className="p-3 font-medium">Starting prompt</th>
                      <th className="p-3 font-medium">Time frames</th>
                    </tr>
                  </thead>
                  <tbody>
                    {aaQuery.data.map((a) => (
                      <tr key={`${a.user_ext}-${a.name}`} className="border-b last:border-0">
                        <td className="p-3">{a.name}</td>
                        <td className="p-3 font-mono">{a.user_ext}</td>
                        <td className="p-3">{a.starting_prompt ?? '—'}</td>
                        <td className="p-3">
                          {a.timeframes.length > 0 ? a.timeframes.join(', ') : '—'}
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
    </div>
  );
}
