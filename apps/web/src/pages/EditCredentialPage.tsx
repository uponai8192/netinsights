import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Save } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import {
  type Credential,
  CredentialApiError,
  type CredentialUpdateRequest,
  type CredentialUpdateResponse,
  getCredentialById,
  updateCredential,
} from '../api/credentials';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormError } from '../components/FormError';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';

function MaskedInput({
  id,
  label,
  value,
  onChange,
  show,
  onToggleShow,
  placeholder,
  autoComplete,
  helpContent,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  show: boolean;
  onToggleShow: () => void;
  placeholder?: string;
  autoComplete?: string;
  helpContent?: React.ReactNode;
}) {
  return (
    <div>
      <div className="flex items-center gap-2">
        <Label htmlFor={id}>{label}</Label>
        {helpContent && <FieldHelp side="right">{helpContent}</FieldHelp>}
      </div>
      <div className="relative mt-1">
        <Input
          id={id}
          type={show ? 'text' : 'password'}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          autoComplete={autoComplete ?? 'off'}
          placeholder={placeholder}
          className="pr-16"
        />
        <button
          type="button"
          onClick={onToggleShow}
          className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded px-2 py-0.5 text-xs"
        >
          {show ? 'Hide' : 'Show'}
        </button>
      </div>
    </div>
  );
}

/**
 * General-purpose credential edit. Lets operators update label,
 * base_url, and (optionally) rotate the API secret in place — without
 * the soft-delete + recreate dance that orphans mappings referencing
 * the old credential id (live-surfaced 2026-06-18 on Atlantech for
 * both 123medical and 50tel when the platform's portal URL rotated).
 *
 * role + auth_method are intentionally NOT editable — they're keyed
 * into the encrypted payload format and changing them mid-life would
 * brick the credential. If those need to change, delete + create.
 */
export function EditCredentialPage() {
  const { id } = useParams<{ id: string }>();
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const credentialQuery = useQuery<Credential, Error>({
    queryKey: ['credential', id],
    queryFn: () => getCredentialById(getAccessTokenSilently, id!),
    enabled: !!id,
  });

  // Form state. null = not-yet-edited (use loaded value). Editing
  // sets to a string (possibly empty).
  const [label, setLabel] = useState<string | null>(null);
  const [baseUrl, setBaseUrl] = useState<string | null>(null);
  const [reseller, setReseller] = useState<string | null>(null);

  // Secret rotation fields — empty by default; populated only when
  // operator wants to rotate.
  const [apiKey, setApiKey] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showApiKey, setShowApiKey] = useState(false);
  const [showClientSecret, setShowClientSecret] = useState(false);
  const [showPassword, setShowPassword] = useState(false);

  const credential = credentialQuery.data;
  const effectiveLabel = label !== null ? label : (credential?.label ?? '');
  const effectiveBaseUrl = baseUrl !== null ? baseUrl : (credential?.base_url ?? '');
  const effectiveReseller = reseller !== null ? reseller : (credential?.reseller ?? '');

  const baseUrlValid = effectiveBaseUrl.trim().startsWith('https://');
  const labelValid = effectiveLabel.trim().length > 0;

  // Whether the operator entered any secret-rotation field. If they
  // entered SOME but not all for OAuth2, that's an incomplete rotate
  // — we require all-or-nothing.
  const anyOauthField =
    clientId.trim() || clientSecret.trim() || username.trim() || password.trim();
  const allOauthFields =
    clientId.trim() && clientSecret.trim() && username.trim() && password.trim();
  const oauthRotationIncomplete =
    credential?.auth_method === 'oauth2_password_grant' && anyOauthField && !allOauthFields;

  const formValid = labelValid && baseUrlValid && !oauthRotationIncomplete;

  const mutation = useMutation<
    CredentialUpdateResponse,
    CredentialApiError,
    CredentialUpdateRequest
  >({
    mutationFn: (req) => updateCredential(getAccessTokenSilently, id!, req),
    onSuccess: (data) => {
      // Clear secret-rotation fields so a back-nav doesn't reveal them.
      setApiKey('');
      setClientId('');
      setClientSecret('');
      setUsername('');
      setPassword('');

      queryClient.setQueryData<Credential>(['credential', id], data.credential);
      void queryClient.invalidateQueries({ queryKey: ['credentials'] });
      navigate('/credentials', { replace: true });
    },
  });

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!formValid || !credential) return;

    const req: CredentialUpdateRequest = {};
    if (label !== null && label.trim() !== credential.label) {
      req.label = label.trim();
    }
    if (baseUrl !== null && baseUrl.trim() !== credential.base_url) {
      req.base_url = baseUrl.trim();
    }
    if (reseller !== null) {
      const trimmed = reseller.trim();
      const current = credential.reseller ?? '';
      if (trimmed !== current) {
        // Empty string in the body becomes a clear request: send null
        // (which our backend treats as "clear the field") only when
        // the operator actually emptied a previously-set value.
        req.reseller = trimmed === '' ? null : trimmed;
      }
    }
    // Secret rotation: only sent when the operator filled in the
    // rotation fields. Same JSON shape as create.
    if (credential.auth_method === 'api_key' && apiKey.trim()) {
      req.secret_payload = JSON.stringify({ api_key: apiKey });
    } else if (credential.auth_method === 'oauth2_password_grant' && allOauthFields) {
      req.secret_payload = JSON.stringify({
        client_id: clientId,
        client_secret: clientSecret,
        username,
        password,
      });
    }

    // No-op submit (nothing changed) — bounce to list without an API call.
    if (Object.keys(req).length === 0) {
      navigate('/credentials', { replace: true });
      return;
    }
    mutation.mutate(req);
  }

  if (credentialQuery.isLoading) {
    return (
      <div className="mx-auto max-w-2xl">
        <Skeleton className="h-9 w-64" />
        <Skeleton className="mt-6 h-96 w-full" />
      </div>
    );
  }

  if (credentialQuery.isError || !credential) {
    return (
      <div className="mx-auto max-w-2xl">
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

  return (
    <div className="mx-auto max-w-2xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Edit credentials</h1>
        <Link to="/credentials" className="text-muted-foreground hover:text-foreground text-sm">
          ← back to credentials
        </Link>
      </div>
      <p className="text-muted-foreground mt-2">
        Editing <strong>{credential.label}</strong>. Role (<code>{credential.role}</code>) and auth
        method (<code>{credential.auth_method}</code>) can't be changed — delete + recreate if you
        need to switch either. Updating the base URL or rotating the secret will trigger a
        validation probe before saving.
      </p>

      <form onSubmit={onSubmit} className="bg-card mt-8 space-y-5 rounded-lg border p-6">
        <div>
          <div className="flex items-center gap-2">
            <Label htmlFor="label">Label</Label>
            <FieldHelp side="right">
              Just for your own reference. Example: <em>"Atlantech destination"</em>.
            </FieldHelp>
          </div>
          <Input
            id="label"
            type="text"
            maxLength={120}
            required
            value={effectiveLabel}
            onChange={(e) => setLabel(e.target.value)}
            className="mt-1"
          />
        </div>

        <div>
          <div className="flex items-center gap-2">
            <Label htmlFor="base_url">Base URL</Label>
            <FieldHelp side="right">
              The full URL of your NetSapiens admin portal. Must start with <code>https://</code>.
            </FieldHelp>
          </div>
          <Input
            id="base_url"
            type="text"
            maxLength={512}
            required
            value={effectiveBaseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            className="mt-1"
          />
          {effectiveBaseUrl.length > 0 && !baseUrlValid && (
            <p className="text-destructive mt-1 text-xs">Base URL must start with https://</p>
          )}
        </div>

        {credential.role === 'destination' && (
          <div>
            <div className="flex items-center gap-2">
              <Label htmlFor="reseller">Reseller / Territory</Label>
              <FieldHelp side="right">
                For Atlantech destinations on the new <code>core1-rkv</code> host, the v2 API
                requires the reseller name (your territory in the Atlantech portal, e.g.{' '}
                <code>My-VoIP</code>). Leave blank for platforms that don't need it.
              </FieldHelp>
            </div>
            <Input
              id="reseller"
              type="text"
              maxLength={200}
              value={effectiveReseller}
              onChange={(e) => setReseller(e.target.value)}
              placeholder="e.g. My-VoIP"
              className="mt-1"
            />
          </div>
        )}

        <fieldset className="space-y-4 rounded-md border border-dashed p-4">
          <legend className="px-2 text-sm font-medium">
            Rotate {credential.auth_method === 'api_key' ? 'API key' : 'OAuth2 credentials'}{' '}
            <span className="text-muted-foreground text-xs font-normal">(optional)</span>
          </legend>
          <p className="text-muted-foreground text-xs">
            Leave blank to keep the existing{' '}
            {credential.auth_method === 'api_key' ? 'API key' : 'OAuth2 credentials'}. Fill in to
            rotate — the new value will be re-encrypted and probed before saving.
          </p>

          {credential.auth_method === 'api_key' && (
            <MaskedInput
              id="api_key"
              label="New API key"
              value={apiKey}
              onChange={setApiKey}
              show={showApiKey}
              onToggleShow={() => setShowApiKey((s) => !s)}
              placeholder="(leave blank to keep current)"
            />
          )}

          {credential.auth_method === 'oauth2_password_grant' && (
            <>
              <div>
                <Label htmlFor="client_id">New client ID</Label>
                <Input
                  id="client_id"
                  type="text"
                  value={clientId}
                  onChange={(e) => setClientId(e.target.value)}
                  autoComplete="off"
                  placeholder="(leave blank to keep current)"
                  className="mt-1"
                />
              </div>
              <MaskedInput
                id="client_secret"
                label="New client secret"
                value={clientSecret}
                onChange={setClientSecret}
                show={showClientSecret}
                onToggleShow={() => setShowClientSecret((s) => !s)}
                placeholder="(leave blank to keep current)"
              />
              <div>
                <Label htmlFor="username">New username</Label>
                <Input
                  id="username"
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  autoComplete="off"
                  placeholder="(leave blank to keep current)"
                  className="mt-1"
                />
              </div>
              <MaskedInput
                id="password"
                label="New password"
                value={password}
                onChange={setPassword}
                show={showPassword}
                onToggleShow={() => setShowPassword((s) => !s)}
                autoComplete="new-password"
                placeholder="(leave blank to keep current)"
              />
              {oauthRotationIncomplete && (
                <p className="text-destructive text-xs">
                  To rotate OAuth2 credentials, fill in all four fields (client ID, client secret,
                  username, password). Leave all four blank to keep the current values.
                </p>
              )}
            </>
          )}
        </fieldset>

        {mutation.isError && (
          <FormError
            status={mutation.error?.status}
            detail={mutation.error?.detail}
            onRetry={() => mutation.reset()}
          />
        )}

        <Button type="submit" variant="contrast" disabled={!formValid || mutation.isPending}>
          <Save />
          {mutation.isPending ? 'Saving…' : 'Save changes'}
        </Button>
      </form>
    </div>
  );
}
