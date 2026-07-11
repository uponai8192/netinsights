import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, CheckCircle2, Save } from 'lucide-react';
import { useEffect, useState } from 'react';

import {
  type TenantSettings,
  TenantSettingsApiError,
  getTenantSettings,
  updateTenantSettings,
} from '../api/tenantSettings';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormCallout } from '../components/FormCallout';
import { FormError } from '../components/FormError';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';

type PageBanner = { kind: 'success'; text: string };

export function SettingsPage() {
  const { getAccessTokenSilently } = useAuth();
  const [banner, setBanner] = useState<PageBanner | null>(null);

  // Auto-dismiss success banners after 5s. Error rendering migrated to inline
  // FormError (no longer a page-level error banner).
  useEffect(() => {
    if (banner?.kind !== 'success') return;
    const t = setTimeout(() => setBanner(null), 5000);
    return () => clearTimeout(t);
  }, [banner]);

  const settingsQuery = useQuery<TenantSettings, Error>({
    queryKey: ['tenant-settings'],
    queryFn: () => getTenantSettings(getAccessTokenSilently),
  });

  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="text-3xl font-bold tracking-tight">Tenant settings</h1>
      <p className="text-muted-foreground mt-2">
        Workspace settings that apply to every migration you run.
      </p>

      <div className="mt-6">
        <FormCallout title="About these settings" storageKey="settings-page-callout-dismissed">
          Default user password is set on every user account during migration. NetSapiens doesn't
          let us read existing passwords through the API, so every user gets reset to a known value.
          Typically tenants use a temporary placeholder they then change.
        </FormCallout>
      </div>

      {banner && (
        <Alert variant="success" className="mt-6">
          <CheckCircle2 />
          <AlertDescription className="flex items-start justify-between gap-4">
            <p className="flex-1">{banner.text}</p>
            <Button variant="outline" size="sm" onClick={() => setBanner(null)}>
              Dismiss
            </Button>
          </AlertDescription>
        </Alert>
      )}

      <div className="mt-8 space-y-6">
        {settingsQuery.isLoading && (
          <Card data-testid="settings-loading">
            <CardContent className="space-y-3 p-6">
              <Skeleton className="h-5 w-48" />
              <Skeleton className="h-9 w-full" />
            </CardContent>
          </Card>
        )}
        {settingsQuery.isError && (
          <Alert variant="destructive">
            <AlertCircle />
            <AlertTitle>Couldn't load settings</AlertTitle>
            <AlertDescription className="flex items-start justify-between gap-3">
              <span className="flex-1 font-mono text-xs">{settingsQuery.error.message}</span>
              <Button variant="outline" size="sm" onClick={() => void settingsQuery.refetch()}>
                Retry
              </Button>
            </AlertDescription>
          </Alert>
        )}
        {settingsQuery.data && (
          <>
            <DefaultPasswordCard
              currentValue={settingsQuery.data.default_user_password}
              onSaved={() => setBanner({ kind: 'success', text: 'Settings saved' })}
            />
            <OutboundProxyCard
              currentValue={settingsQuery.data.outbound_proxy_server}
              onSaved={() => setBanner({ kind: 'success', text: 'Settings saved' })}
            />
            <CloudSoftphoneCidCard
              currentValue={settingsQuery.data.cloud_softphone_cid}
              onSaved={() => setBanner({ kind: 'success', text: 'Settings saved' })}
            />
            <SmtpOverrideCard
              current={settingsQuery.data}
              onSaved={() => setBanner({ kind: 'success', text: 'Settings saved' })}
            />
          </>
        )}
      </div>
    </div>
  );
}

// ----- sub-components --------------------------------------------------------

function DefaultPasswordCard({
  currentValue,
  onSaved,
}: {
  currentValue: string;
  onSaved: (newValue: string) => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  // Edited state is null until the user starts typing; localValue derives
  // from (editedValue ?? currentValue) so a refetch / save-success that
  // changes currentValue is reflected without a setState-in-effect dance.
  const [editedValue, setEditedValue] = useState<string | null>(null);
  const [show, setShow] = useState(false);

  const localValue = editedValue ?? currentValue;
  const dirty = editedValue !== null && editedValue !== currentValue;

  const mutation = useMutation<TenantSettings, TenantSettingsApiError, string>({
    mutationFn: (value) =>
      updateTenantSettings(getAccessTokenSilently, { default_user_password: value }),
    onSuccess: (data) => {
      queryClient.setQueryData<TenantSettings>(['tenant-settings'], data);
      // Reset edited state so the input re-derives from the new currentValue
      // and the Save button becomes disabled (not dirty) again.
      setEditedValue(null);
      onSaved(data.default_user_password);
    },
  });

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <CardTitle>Default end-user password</CardTitle>
          <FieldHelp side="right">
            This password is set on every end-user account during migration. End users don't have to
            change it on first login.
          </FieldHelp>
        </div>
      </CardHeader>
      <CardContent>
        <p className="text-muted-foreground text-sm">
          This password will be set on every end-user account during migration. End users do not
          have to change it on first login. NetSapiens does not expose retrievable user passwords
          through its API, so migration must reset every user to a known value.
        </p>

        <div className="mt-4">
          <Label htmlFor="default_user_password" className="sr-only">
            Default user password
          </Label>
          <div className="relative">
            <Input
              id="default_user_password"
              type={show ? 'text' : 'password'}
              value={localValue}
              onChange={(e) => setEditedValue(e.target.value)}
              autoComplete="off"
              className="pr-16"
            />
            <button
              type="button"
              onClick={() => setShow((s) => !s)}
              className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded px-2 py-0.5 text-xs"
            >
              {show ? 'Hide' : 'Show'}
            </button>
          </div>
        </div>
        {localValue.length > 0 && localValue.length < 8 && (
          <p className="mt-2 text-xs text-amber-300">
            We recommend at least 8 characters. (Not enforced.)
          </p>
        )}

        {mutation.isError && (
          <div className="mt-4">
            <FormError
              status={mutation.error?.status}
              detail={mutation.error?.detail}
              onRetry={() => mutation.reset()}
            />
          </div>
        )}

        <div className="mt-4 flex justify-end">
          <Button
            data-testid="save-default-password"
            variant="contrast"
            onClick={() => mutation.mutate(localValue)}
            disabled={!dirty || mutation.isPending}
          >
            <Save />
            {mutation.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function OutboundProxyCard({
  currentValue,
  onSaved,
}: {
  currentValue: string | null;
  onSaved: (newValue: string | null) => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [editedValue, setEditedValue] = useState<string | null>(null);

  const localValue = editedValue ?? currentValue ?? '';
  const dirty = editedValue !== null && editedValue !== (currentValue ?? '');

  const mutation = useMutation<TenantSettings, TenantSettingsApiError, string>({
    mutationFn: (value) =>
      updateTenantSettings(getAccessTokenSilently, {
        outbound_proxy_server: value === '' ? null : value,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData<TenantSettings>(['tenant-settings'], data);
      setEditedValue(null);
      onSaved(data.outbound_proxy_server);
    },
  });

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <CardTitle>Outbound proxy / SIP server</CardTitle>
          <FieldHelp side="right">
            The SIP edge / outbound-proxy short-name applied to every migrated device's
            "device-provisioning-registration-core-server" field. NetSapiens expects the short name
            (no FQDN, no brackets). Overrides the per-credential default.
          </FieldHelp>
        </div>
      </CardHeader>
      <CardContent>
        <p className="text-muted-foreground text-sm">
          The short-name SIP edge this tenant's migrated devices will register against (e.g.{' '}
          <code>MyVoip-1</code>, <code>core1-rkv</code>). Leave blank to fall back to the
          destination credential's default proxy. Use the short name only — NetSapiens rejects FQDNs
          and bracketed values on this field.
        </p>
        <div className="mt-4">
          <Label htmlFor="outbound_proxy_server">Outbound proxy server</Label>
          <Input
            id="outbound_proxy_server"
            type="text"
            value={localValue}
            onChange={(e) => setEditedValue(e.target.value)}
            autoComplete="off"
            placeholder="e.g. MyVoip-1"
            className="mt-2"
          />
        </div>

        {mutation.isError && (
          <div className="mt-4">
            <FormError
              status={mutation.error?.status}
              detail={mutation.error?.detail}
              onRetry={() => mutation.reset()}
            />
          </div>
        )}

        <div className="mt-4 flex justify-end">
          <Button
            data-testid="save-outbound-proxy"
            variant="contrast"
            onClick={() => mutation.mutate(localValue)}
            disabled={!dirty || mutation.isPending}
          >
            <Save />
            {mutation.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function CloudSoftphoneCidCard({
  currentValue,
  onSaved,
}: {
  currentValue: string | null;
  onSaved: (newValue: string | null) => void;
}) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [editedValue, setEditedValue] = useState<string | null>(null);

  const localValue = editedValue ?? currentValue ?? '';
  const dirty = editedValue !== null && editedValue !== (currentValue ?? '');

  const mutation = useMutation<TenantSettings, TenantSettingsApiError, string>({
    mutationFn: (value) =>
      updateTenantSettings(getAccessTokenSilently, {
        // empty string clears the column (sent as null)
        cloud_softphone_cid: value === '' ? null : value,
      }),
    onSuccess: (data) => {
      queryClient.setQueryData<TenantSettings>(['tenant-settings'], data);
      setEditedValue(null);
      onSaved(data.cloud_softphone_cid);
    },
  });

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <CardTitle>Cloud Softphone CID</CardTitle>
          <FieldHelp side="right">
            The white-label Acrobits Cloud Softphone identifier for this tenant (e.g. "MyVoip-1").
            Display-only today — used so operators see which build to install for this workspace.
          </FieldHelp>
        </div>
      </CardHeader>
      <CardContent>
        <p className="text-muted-foreground text-sm">
          Identifies which Acrobits build users install. Find this in your Acrobits Cloud Softphone
          admin (cloudsoftphone.com) under the production export's CID field.
        </p>
        <div className="mt-4">
          <Label htmlFor="cloud_softphone_cid">Cloud Softphone CID</Label>
          <Input
            id="cloud_softphone_cid"
            type="text"
            value={localValue}
            onChange={(e) => setEditedValue(e.target.value)}
            autoComplete="off"
            placeholder="e.g. MyVoip-1"
            className="mt-2"
          />
        </div>

        {mutation.isError && (
          <div className="mt-4">
            <FormError
              status={mutation.error?.status}
              detail={mutation.error?.detail}
              onRetry={() => mutation.reset()}
            />
          </div>
        )}

        <div className="mt-4 flex justify-end">
          <Button
            data-testid="save-cloud-softphone-cid"
            variant="contrast"
            onClick={() => mutation.mutate(localValue)}
            disabled={!dirty || mutation.isPending}
          >
            <Save />
            {mutation.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

type SmtpDraft = {
  smtp_from_address: string;
  smtp_hostname: string;
  smtp_port: string;
  smtp_username: string;
  // password: null = no change, '' = clear, string = new value
  smtp_password: string | null;
};

function SmtpOverrideCard({ current, onSaved }: { current: TenantSettings; onSaved: () => void }) {
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const [showPassword, setShowPassword] = useState(false);
  // null entries -> not edited yet -> derive from current
  const [draft, setDraft] = useState<SmtpDraft>({
    smtp_from_address: current.smtp_from_address ?? '',
    smtp_hostname: current.smtp_hostname ?? '',
    smtp_port: current.smtp_port ?? '',
    smtp_username: current.smtp_username ?? '',
    smtp_password: null,
  });

  const baseDirty =
    draft.smtp_from_address !== (current.smtp_from_address ?? '') ||
    draft.smtp_hostname !== (current.smtp_hostname ?? '') ||
    draft.smtp_port !== (current.smtp_port ?? '') ||
    draft.smtp_username !== (current.smtp_username ?? '');
  const passwordDirty = draft.smtp_password !== null;
  const dirty = baseDirty || passwordDirty;

  const mutation = useMutation<TenantSettings, TenantSettingsApiError, void>({
    mutationFn: () => {
      const updates: Record<string, string | null> = {};
      // Convert empty-string non-secret fields to null = clear, otherwise send literal
      const fieldFor = (
        key: 'smtp_from_address' | 'smtp_hostname' | 'smtp_port' | 'smtp_username',
      ): string | null => (draft[key].trim() === '' ? null : draft[key].trim());
      updates.smtp_from_address = fieldFor('smtp_from_address');
      updates.smtp_hostname = fieldFor('smtp_hostname');
      updates.smtp_port = fieldFor('smtp_port');
      updates.smtp_username = fieldFor('smtp_username');
      if (passwordDirty && draft.smtp_password !== null) {
        // empty string is the documented "clear" signal accepted by the API
        updates.smtp_password = draft.smtp_password;
      }
      return updateTenantSettings(getAccessTokenSilently, updates);
    },
    onSuccess: (data) => {
      queryClient.setQueryData<TenantSettings>(['tenant-settings'], data);
      setDraft({
        smtp_from_address: data.smtp_from_address ?? '',
        smtp_hostname: data.smtp_hostname ?? '',
        smtp_port: data.smtp_port ?? '',
        smtp_username: data.smtp_username ?? '',
        smtp_password: null,
      });
      onSaved();
    },
  });

  const clearPassword = () => setDraft((d) => ({ ...d, smtp_password: '' }));

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <CardTitle>SMTP override (per-tenant)</CardTitle>
          <FieldHelp side="right">
            When all 5 fields are set, every domain migration applies your SMTP to the destination
            so voicemail-to-email + portal notifications send through your infrastructure. Partial
            config falls back to the operator's defaults.
          </FieldHelp>
        </div>
      </CardHeader>
      <CardContent>
        <p className="text-muted-foreground text-sm">
          Configure SMTP for voicemail-to-email and portal notifications. Set all five fields to
          enable. Leave any field blank to fall back to the operator's defaults. The password is
          encrypted at rest; we never display it once saved.
        </p>

        <div className="mt-4 grid gap-4">
          <div>
            <Label htmlFor="smtp_from_address">From address</Label>
            <Input
              id="smtp_from_address"
              type="email"
              value={draft.smtp_from_address}
              onChange={(e) => setDraft((d) => ({ ...d, smtp_from_address: e.target.value }))}
              autoComplete="off"
              placeholder="no_reply@yourdomain.com"
              className="mt-2"
            />
          </div>
          <div>
            <Label htmlFor="smtp_hostname">SMTP server</Label>
            <Input
              id="smtp_hostname"
              type="text"
              value={draft.smtp_hostname}
              onChange={(e) => setDraft((d) => ({ ...d, smtp_hostname: e.target.value }))}
              autoComplete="off"
              placeholder="ssl://smtp.mailgun.org"
              className="mt-2"
            />
          </div>
          <div>
            <Label htmlFor="smtp_port">SMTP port</Label>
            <Input
              id="smtp_port"
              type="text"
              value={draft.smtp_port}
              onChange={(e) => setDraft((d) => ({ ...d, smtp_port: e.target.value }))}
              autoComplete="off"
              placeholder="465"
              className="mt-2"
            />
          </div>
          <div>
            <Label htmlFor="smtp_username">SMTP username</Label>
            <Input
              id="smtp_username"
              type="text"
              value={draft.smtp_username}
              onChange={(e) => setDraft((d) => ({ ...d, smtp_username: e.target.value }))}
              autoComplete="off"
              placeholder="no_reply@yourdomain.com"
              className="mt-2"
            />
          </div>
          <div>
            <div className="flex items-center justify-between">
              <Label htmlFor="smtp_password">
                SMTP password{' '}
                <span className="text-muted-foreground text-xs">
                  {current.smtp_password_set ? '(set — leave blank to keep current)' : '(not set)'}
                </span>
              </Label>
              {current.smtp_password_set && draft.smtp_password === null && (
                <button
                  type="button"
                  onClick={clearPassword}
                  className="text-muted-foreground hover:text-destructive text-xs"
                >
                  Clear
                </button>
              )}
            </div>
            <div className="relative mt-2">
              <Input
                id="smtp_password"
                type={showPassword ? 'text' : 'password'}
                value={draft.smtp_password ?? ''}
                onChange={(e) => setDraft((d) => ({ ...d, smtp_password: e.target.value }))}
                autoComplete="new-password"
                placeholder={current.smtp_password_set ? '••••••••' : 'Enter SMTP password'}
                className="pr-16"
              />
              <button
                type="button"
                onClick={() => setShowPassword((s) => !s)}
                className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded px-2 py-0.5 text-xs"
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>
            {draft.smtp_password === '' && (
              <p className="mt-2 text-xs text-amber-300">Saving will clear the stored password.</p>
            )}
          </div>
        </div>

        {mutation.isError && (
          <div className="mt-4">
            <FormError
              status={mutation.error?.status}
              detail={mutation.error?.detail}
              onRetry={() => mutation.reset()}
            />
          </div>
        )}

        <div className="mt-4 flex justify-end">
          <Button
            data-testid="save-smtp-override"
            variant="contrast"
            onClick={() => mutation.mutate()}
            disabled={!dirty || mutation.isPending}
          >
            <Save />
            {mutation.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
