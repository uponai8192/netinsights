import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Save } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import {
  type Credential,
  CredentialApiError,
  getCredentialById,
  updateCredentialPortalAuth,
} from '../api/credentials';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormError } from '../components/FormError';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';

/**
 * Phase 4-MVP 2026-06-01: lets an operator add / rotate / clear the
 * portal scraper auth on an existing destination credential without
 * having to delete + recreate (which would lose the audit history
 * and require re-entering the API auth secret).
 *
 * Scope intentionally narrow: just portal_username + portal_password.
 * Other credential fields (label, base_url, the main secret) stay
 * unchanged. The PATCH endpoint at /api/credentials/{id}/portal-auth
 * enforces this on the backend.
 */
export function EditCredentialPortalAuthPage() {
  const { id } = useParams<{ id: string }>();
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const credentialQuery = useQuery<Credential, Error>({
    queryKey: ['credential', id],
    queryFn: () => getCredentialById(getAccessTokenSilently, id!),
    enabled: !!id,
  });

  // Form state. portalUsername === null while the form is still
  // hydrating; once we have the loaded value we initialize from it
  // via a derived `effectiveUsername` below.
  const [portalUsername, setPortalUsername] = useState<string | null>(null);
  const [portalPassword, setPortalPassword] = useState<string>('');
  const [showPassword, setShowPassword] = useState(false);
  const [clearPassword, setClearPassword] = useState(false);

  const credential = credentialQuery.data;
  const effectiveUsername =
    portalUsername !== null ? portalUsername : (credential?.portal_username ?? '');

  const mutation = useMutation<Credential, CredentialApiError, void>({
    mutationFn: async () => {
      if (!id) throw new Error('no credential id');
      // null means "no change" on the wire.
      const usernameChanged =
        portalUsername !== null && portalUsername !== (credential?.portal_username ?? '');
      const usernamePayload: string | null | undefined = usernameChanged
        ? portalUsername === ''
          ? '' // user blanked it → clear on the server
          : portalUsername
        : undefined;
      // password: null = no change, "" = clear, value = set
      const passwordPayload: string | null | undefined = clearPassword
        ? ''
        : portalPassword
          ? portalPassword
          : undefined;
      return updateCredentialPortalAuth(getAccessTokenSilently, id, {
        portal_username: usernamePayload,
        portal_password: passwordPayload,
      });
    },
    onSuccess: (data) => {
      queryClient.setQueryData<Credential>(['credential', id], data);
      void queryClient.invalidateQueries({ queryKey: ['credentials'] });
      navigate('/credentials', { replace: true });
    },
  });

  if (credentialQuery.isLoading) {
    return (
      <div className="mx-auto max-w-xl">
        <Skeleton className="h-9 w-64" />
        <Skeleton className="mt-6 h-40 w-full" />
      </div>
    );
  }

  if (credentialQuery.isError || !credential) {
    return (
      <div className="mx-auto max-w-xl">
        <Alert variant="destructive">
          <AlertTitle>Couldn't load credential</AlertTitle>
          <AlertDescription>{credentialQuery.error?.message ?? 'unknown error'}</AlertDescription>
        </Alert>
        <div className="mt-4">
          <Link to="/credentials" className="text-muted-foreground hover:text-foreground text-sm">
            ← back to credentials
          </Link>
        </div>
      </div>
    );
  }

  const hasPortalPasswordSet = credential.portal_credentials_set;

  return (
    <div className="mx-auto max-w-xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Portal scraper auth</h1>
        <Link to="/credentials" className="text-muted-foreground hover:text-foreground text-sm">
          ← back to credentials
        </Link>
      </div>
      <p className="text-muted-foreground mt-2">
        Editing <strong>{credential.label}</strong>. Update or clear the portal scraper auth used by
        the auto-attendant menu writer. The main API credentials are not touched.
      </p>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          mutation.mutate();
        }}
        className="bg-card mt-8 space-y-5 rounded-lg border p-6"
      >
        <div>
          <div className="flex items-center gap-2">
            <Label htmlFor="portal_username">Portal username</Label>
            <FieldHelp side="right">
              The CakePHP portal login user (e.g. <code>1000@MyVoip</code>). Used only for
              auto-attendant menu writes. Leave blank to clear.
            </FieldHelp>
          </div>
          <Input
            id="portal_username"
            type="text"
            value={effectiveUsername}
            onChange={(e) => setPortalUsername(e.target.value)}
            autoComplete="off"
            placeholder="e.g. 1000@MyVoip"
            className="mt-2"
          />
        </div>

        <div>
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Label htmlFor="portal_password">Portal password</Label>
              <FieldHelp side="right">
                Password for the portal user. Write-only — we never display the current value. Leave
                blank to keep the existing password; click Clear to remove it entirely.
              </FieldHelp>
            </div>
            {hasPortalPasswordSet && !clearPassword && (
              <button
                type="button"
                onClick={() => {
                  setClearPassword(true);
                  setPortalPassword('');
                }}
                className="text-muted-foreground hover:text-destructive text-xs"
              >
                Clear
              </button>
            )}
            {clearPassword && (
              <button
                type="button"
                onClick={() => setClearPassword(false)}
                className="text-muted-foreground hover:text-foreground text-xs"
              >
                Cancel clear
              </button>
            )}
          </div>
          <div className="relative mt-2">
            <Input
              id="portal_password"
              type={showPassword ? 'text' : 'password'}
              value={portalPassword}
              onChange={(e) => setPortalPassword(e.target.value)}
              autoComplete="new-password"
              placeholder={
                clearPassword
                  ? '(will be cleared)'
                  : hasPortalPasswordSet
                    ? '(leave blank to keep current)'
                    : 'Enter portal password'
              }
              disabled={clearPassword}
              className="pr-16"
            />
            <button
              type="button"
              onClick={() => setShowPassword((s) => !s)}
              className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded px-2 py-0.5 text-xs"
              disabled={clearPassword}
            >
              {showPassword ? 'Hide' : 'Show'}
            </button>
          </div>
          {clearPassword && (
            <p className="mt-2 text-xs text-amber-300">
              Saving will clear the stored portal password.
            </p>
          )}
        </div>

        {mutation.isError && (
          <FormError
            status={mutation.error?.status}
            detail={mutation.error?.detail}
            onRetry={() => mutation.reset()}
          />
        )}

        <Button type="submit" variant="contrast" disabled={mutation.isPending}>
          <Save />
          {mutation.isPending ? 'Saving…' : 'Save'}
        </Button>
      </form>
    </div>
  );
}
