import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Save } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import {
  type AuthMethod,
  CredentialApiError,
  type CredentialCreateRequest,
  type CredentialCreateResponse,
  type CredentialRole,
  createCredential,
} from '../api/credentials';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormCallout } from '../components/FormCallout';
import { FormError } from '../components/FormError';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { RadioGroup, RadioGroupItem } from '../components/ui/radio-group';
import { cn } from '../lib/cn';

import type { CreateBannerState } from './CredentialsPage';

function MaskedInput({
  id,
  label,
  value,
  onChange,
  show,
  onToggleShow,
  autoComplete,
  helpContent,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  show: boolean;
  onToggleShow: () => void;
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
          required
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

export function AddCredentialsPage() {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const [label, setLabel] = useState('');
  const [role, setRole] = useState<CredentialRole>('source');
  const [baseUrl, setBaseUrl] = useState('');
  const [authMethod, setAuthMethod] = useState<AuthMethod>('api_key');

  const [apiKey, setApiKey] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');

  const [showApiKey, setShowApiKey] = useState(false);
  const [showClientSecret, setShowClientSecret] = useState(false);
  const [showPassword, setShowPassword] = useState(false);

  // Optional per-credential portal scraper auth (Phase 4-MVP 2026-06-01).
  // Only meaningful on destination credentials; leave blank to skip.
  const [portalUsername, setPortalUsername] = useState('');
  const [portalPassword, setPortalPassword] = useState('');
  const [showPortalPassword, setShowPortalPassword] = useState(false);

  // Atlantech reseller / territory name (e.g., "My-VoIP"). Required by
  // /ns-api/v2/domains writes on core1-rkv hosts. Only meaningful on
  // destination credentials; leave blank for platforms that don't need it.
  const [reseller, setReseller] = useState('');

  const baseUrlValid = baseUrl.trim().startsWith('https://');
  const labelValid = label.trim().length > 0;
  const secretsValid =
    authMethod === 'api_key'
      ? apiKey.trim().length > 0
      : clientId.trim().length > 0 &&
        clientSecret.trim().length > 0 &&
        username.trim().length > 0 &&
        password.trim().length > 0;
  const formValid = labelValid && baseUrlValid && secretsValid;

  const mutation = useMutation<
    CredentialCreateResponse,
    CredentialApiError,
    CredentialCreateRequest
  >({
    mutationFn: (req) => createCredential(getAccessTokenSilently, req),
    onSuccess: (data) => {
      // Clear sensitive fields before navigating. The component unmounts on
      // navigate so React state is dropped, but explicit clearing defends
      // against React Router state-preservation surprises and against a back
      // navigation re-mounting with the prior buffer in the DOM.
      setApiKey('');
      setClientId('');
      setClientSecret('');
      setUsername('');
      setPassword('');
      setPortalUsername('');
      setPortalPassword('');
      setReseller('');

      void queryClient.invalidateQueries({ queryKey: ['credentials'] });

      const bannerState: CreateBannerState =
        data.probe.status === 'ok'
          ? { kind: 'create-success', label: data.credential.label }
          : {
              kind: 'create-warning',
              label: data.credential.label,
              error: data.probe.error ?? 'unknown error',
            };

      navigate('/credentials', { state: { bannerState }, replace: true });
    },
  });

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!formValid) return;
    const secret_payload =
      authMethod === 'api_key'
        ? JSON.stringify({ api_key: apiKey })
        : JSON.stringify({
            client_id: clientId,
            client_secret: clientSecret,
            username,
            password,
          });
    // Portal fields: only relevant on destination credentials. Empty
    // string from the form → undefined on the wire (so the API treats
    // it as "not provided" rather than "explicitly empty").
    const portalUsernameValue = portalUsername.trim();
    const portalPasswordValue = portalPassword; // don't trim; password chars
    const resellerValue = reseller.trim();
    mutation.mutate({
      label: label.trim(),
      role,
      base_url: baseUrl.trim(),
      auth_method: authMethod,
      secret_payload,
      portal_username: portalUsernameValue || undefined,
      portal_password: portalPasswordValue || undefined,
      reseller: resellerValue || undefined,
    });
  }

  return (
    <div className="mx-auto max-w-2xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Add credentials</h1>
        <Link to="/credentials" className="text-muted-foreground hover:text-foreground text-sm">
          ← back to credentials
        </Link>
      </div>
      <p className="text-muted-foreground mt-2">
        Save NetSapiens credentials for one of your platforms. We'll verify them with a quick probe
        before saving.
      </p>

      <div className="mt-6">
        <FormCallout title="What you'll need" storageKey="credentials-form-callout-dismissed">
          Your NetSapiens platform URL (looks like <code>https://portal.viirtue.com</code>), whether
          this is your source or destination, and the credentials you use to sign in (an API key, or
          a client ID + client secret + username + password).
        </FormCallout>
      </div>

      <form onSubmit={onSubmit} className="bg-card mt-8 space-y-5 rounded-lg border p-6">
        <div>
          <div className="flex items-center gap-2">
            <Label htmlFor="label">Label</Label>
            <FieldHelp side="right">
              Just for your own reference — not shown to anyone else. Example:{' '}
              <em>"Old Viirtue platform"</em>.
            </FieldHelp>
          </div>
          <Input
            id="label"
            type="text"
            maxLength={120}
            required
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder='e.g., "Old Viirtue platform"'
            className="mt-1"
          />
        </div>

        <fieldset>
          <div className="flex items-center gap-2">
            <legend className="text-sm font-medium">Role</legend>
            <FieldHelp side="right">
              Pick <strong>source</strong> if this is the platform you're migrating away from;{' '}
              <strong>destination</strong> if it's the platform you're migrating to.
            </FieldHelp>
          </div>
          <RadioGroup
            value={role}
            onValueChange={(v) => setRole(v as CredentialRole)}
            className="mt-2 flex gap-3"
          >
            {(['source', 'destination'] as const).map((r) => (
              <Label
                key={r}
                htmlFor={`role-${r}`}
                className={cn(
                  'flex-1 cursor-pointer rounded-md border px-3 py-2 text-sm',
                  role === r
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-input bg-background text-muted-foreground hover:border-muted-foreground',
                )}
              >
                <RadioGroupItem id={`role-${r}`} value={r} className="sr-only" />
                {r}
              </Label>
            ))}
          </RadioGroup>
        </fieldset>

        <div>
          <div className="flex items-center gap-2">
            <Label htmlFor="base_url">Base URL</Label>
            <FieldHelp side="right">
              The full URL of your NetSapiens admin portal. It should start with{' '}
              <code>https://</code>. Example: <code>https://portal.viirtue.com</code>.
            </FieldHelp>
          </div>
          <Input
            id="base_url"
            type="text"
            maxLength={512}
            required
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://your-netsapiens.example.com"
            className="mt-1"
          />
          {baseUrl.length > 0 && !baseUrlValid && (
            <p className="text-destructive mt-1 text-xs">Base URL must start with https://</p>
          )}
        </div>

        <fieldset>
          <div className="flex items-center gap-2">
            <legend className="text-sm font-medium">Auth method</legend>
            <FieldHelp side="right">
              How you sign in to this NetSapiens platform. Most newer platforms use an{' '}
              <strong>API key</strong>. If you sign in with a username and password, pick{' '}
              <strong>OAuth2</strong>.
            </FieldHelp>
          </div>
          <RadioGroup
            value={authMethod}
            onValueChange={(v) => setAuthMethod(v as AuthMethod)}
            className="mt-2 flex gap-3"
          >
            {(
              [
                { value: 'api_key', label: 'API key' },
                { value: 'oauth2_password_grant', label: 'OAuth2 password grant' },
              ] as const
            ).map((opt) => (
              <Label
                key={opt.value}
                htmlFor={`auth-${opt.value}`}
                className={cn(
                  'flex-1 cursor-pointer rounded-md border px-3 py-2 text-sm',
                  authMethod === opt.value
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-input bg-background text-muted-foreground hover:border-muted-foreground',
                )}
              >
                <RadioGroupItem id={`auth-${opt.value}`} value={opt.value} className="sr-only" />
                {opt.label}
              </Label>
            ))}
          </RadioGroup>
        </fieldset>

        {authMethod === 'api_key' && (
          <MaskedInput
            id="api_key"
            label="API key"
            value={apiKey}
            onChange={setApiKey}
            show={showApiKey}
            onToggleShow={() => setShowApiKey((s) => !s)}
            helpContent={
              <>
                Found in your NetSapiens admin portal under <em>API Access</em> or <em>Tokens</em>.
                Looks like a long alphanumeric string.
              </>
            }
          />
        )}

        {authMethod === 'oauth2_password_grant' && (
          <>
            <div>
              <div className="flex items-center gap-2">
                <Label htmlFor="client_id">Client ID</Label>
                <FieldHelp side="right">
                  A short identifier for your OAuth2 client — usually provided when your NetSapiens
                  API access was set up.
                </FieldHelp>
              </div>
              <Input
                id="client_id"
                type="text"
                required
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                autoComplete="off"
                className="mt-1"
              />
            </div>
            <MaskedInput
              id="client_secret"
              label="Client secret"
              value={clientSecret}
              onChange={setClientSecret}
              show={showClientSecret}
              onToggleShow={() => setShowClientSecret((s) => !s)}
              helpContent={
                <>
                  The secret paired with your client ID. Treat like a password — provided when your
                  NetSapiens API access was set up.
                </>
              }
            />
            <div>
              <div className="flex items-center gap-2">
                <Label htmlFor="username">Username</Label>
                <FieldHelp side="right">
                  The admin username you sign in with on this NetSapiens platform.
                </FieldHelp>
              </div>
              <Input
                id="username"
                type="text"
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="off"
                className="mt-1"
              />
            </div>
            <MaskedInput
              id="password"
              label="Password"
              value={password}
              onChange={setPassword}
              show={showPassword}
              onToggleShow={() => setShowPassword((s) => !s)}
              autoComplete="new-password"
              helpContent={<>The password for the admin user above.</>}
            />
          </>
        )}

        {role === 'destination' && (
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
              value={reseller}
              onChange={(e) => setReseller(e.target.value)}
              placeholder="e.g. My-VoIP"
              className="mt-1"
            />
          </div>
        )}

        {role === 'destination' && (
          <fieldset className="space-y-4 rounded-md border border-dashed p-4">
            <legend className="px-2 text-sm font-medium">
              Portal scraper auth{' '}
              <span className="text-muted-foreground text-xs font-normal">(optional)</span>
            </legend>
            <p className="text-muted-foreground text-xs">
              Used only by the auto-attendant menu writer to replay the CakePHP portal form (the v2
              API drops AA menu tiers silently). Leave blank to skip — the writer then falls back to
              the operator's <code>ATLANTECH_PORTAL_PASSWORD</code> env var.
            </p>
            <div>
              <Label htmlFor="portal_username">Portal username</Label>
              <Input
                id="portal_username"
                type="text"
                value={portalUsername}
                onChange={(e) => setPortalUsername(e.target.value)}
                autoComplete="off"
                placeholder="e.g. 1000@MyVoip"
                className="mt-2"
              />
            </div>
            <div>
              <Label htmlFor="portal_password">Portal password</Label>
              <div className="relative mt-2">
                <Input
                  id="portal_password"
                  type={showPortalPassword ? 'text' : 'password'}
                  value={portalPassword}
                  onChange={(e) => setPortalPassword(e.target.value)}
                  autoComplete="new-password"
                  className="pr-16"
                />
                <button
                  type="button"
                  onClick={() => setShowPortalPassword((s) => !s)}
                  className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded px-2 py-0.5 text-xs"
                >
                  {showPortalPassword ? 'Hide' : 'Show'}
                </button>
              </div>
            </div>
          </fieldset>
        )}

        {mutation.isError && (
          <FormError
            status={mutation.error?.status}
            detail={mutation.error?.detail}
            onRetry={() => mutation.reset()}
          />
        )}

        <Button type="submit" variant="contrast" disabled={!formValid || mutation.isPending}>
          <Save />
          {mutation.isPending ? 'Saving…' : 'Save credentials'}
        </Button>
      </form>
    </div>
  );
}
