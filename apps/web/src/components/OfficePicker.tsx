/**
 * NetInsights office-manager credential + domain picker.
 *
 * Shared across the four office-manager pages (Users, Call Queues, Auto
 * Attendants, Call History). Renders a source-credential Select plus a
 * domain text input; the parent owns the selected credentialId + domain
 * state and only queries live data once both are set.
 *
 * Credential list is filtered to role === 'source' to match the
 * SourceDomainsPage convention (office-manager reads the same
 * platforms).
 */

import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { type Credential, listCredentials } from '../api/credentials';
import { useAuth } from '../auth/useAuth';
import { Card, CardContent } from './ui/card';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select';
import { Skeleton } from './ui/skeleton';

export interface OfficePickerProps {
  credentialId: string;
  domain: string;
  onCredentialChange: (next: string) => void;
  onDomainChange: (next: string) => void;
}

export function OfficePicker({
  credentialId,
  domain,
  onCredentialChange,
  onDomainChange,
}: OfficePickerProps) {
  const { getAccessTokenSilently } = useAuth();

  const credentialsQuery = useQuery<Credential[], Error>({
    queryKey: ['credentials'],
    queryFn: () => listCredentials(getAccessTokenSilently),
  });

  const sourceCredentials = useMemo(
    () => (credentialsQuery.data ?? []).filter((c) => c.role === 'source'),
    [credentialsQuery.data],
  );

  return (
    <Card className="mt-6">
      <CardContent className="grid gap-4 p-5 sm:grid-cols-2">
        <div>
          <Label htmlFor="office-credential">Source credential</Label>
          {credentialsQuery.isLoading ? (
            <Skeleton className="mt-2 h-9 w-full" />
          ) : (
            <Select value={credentialId} onValueChange={onCredentialChange}>
              <SelectTrigger id="office-credential" className="mt-2">
                <SelectValue placeholder="Choose a credential" />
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
        </div>
        <div>
          <Label htmlFor="office-domain">Domain</Label>
          <Input
            id="office-domain"
            className="mt-2 font-mono"
            placeholder="e.g. acme.example.com"
            value={domain}
            onChange={(e) => onDomainChange(e.target.value)}
          />
        </div>
      </CardContent>
    </Card>
  );
}
