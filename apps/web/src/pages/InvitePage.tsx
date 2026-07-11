/**
 * Admin-facing invite page. Generates a single-use signup URL for a new
 * client. Email delivery is out of scope for Phase 1 — the admin copies the
 * generated URL and sends it out-of-band. The success-state URL copy widget
 * is therefore load-bearing, not just a confirmation.
 *
 * Phase 1.6b-ii-b refactor: surgical shadcn-primitive migration. Inline
 * InviteApiError class so FormError can humanize 4xx/5xx responses (same
 * inline pattern as SignupPage; promoted to shared util on rule-of-three).
 */
import { useMutation } from '@tanstack/react-query';
import { CheckCircle2, Send } from 'lucide-react';
import { useState } from 'react';

import { authedFetch } from '../auth/api';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormError } from '../components/FormError';
import { Alert, AlertDescription } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import type { InvitationResponse } from '../types/api';

class InviteApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'InviteApiError';
    this.status = status;
    this.detail = detail;
  }
}

// authedFetch (apps/web/src/auth/api.ts) throws Error with message shape
// "${path} failed: ${status} ${text}". Parse the status + the body (whose
// detail may be a JSON {detail: "..."} envelope) back into structured form so
// FormError can humanize via its (status, detail) inputs.
function toInviteApiError(e: unknown): InviteApiError {
  const msg = e instanceof Error ? e.message : 'Request failed';
  const match = msg.match(/failed:\s+(\d{3})\s+(.*)$/s);
  if (!match) return new InviteApiError(0, msg);
  const status = Number(match[1]);
  const body = match[2];
  // Body may be a JSON envelope; try to pull out a string `detail`.
  try {
    const parsed: unknown = JSON.parse(body);
    if (
      parsed &&
      typeof parsed === 'object' &&
      'detail' in parsed &&
      typeof (parsed as { detail: unknown }).detail === 'string'
    ) {
      return new InviteApiError(status, (parsed as { detail: string }).detail);
    }
  } catch {
    // not JSON; fall through to using the raw body as detail
  }
  return new InviteApiError(status, body);
}

type CreateInput = { email: string; tenant_name: string };

export function InvitePage() {
  const { getAccessTokenSilently } = useAuth();
  const [email, setEmail] = useState('');
  const [tenantName, setTenantName] = useState('');

  const mutation = useMutation<InvitationResponse, InviteApiError, CreateInput>({
    mutationFn: async (input) => {
      try {
        return await authedFetch<InvitationResponse>(
          () => getAccessTokenSilently(),
          '/api/admin/invitations',
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(input),
          },
        );
      } catch (e: unknown) {
        throw toInviteApiError(e);
      }
    },
  });

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    mutation.mutate({ email, tenant_name: tenantName });
  };

  const onSendAnother = () => {
    mutation.reset();
    setEmail('');
    setTenantName('');
  };

  if (mutation.isSuccess && mutation.data?.signup_url) {
    // signup_url is truthy at this check; assert the narrower type for InviteSuccess.
    const data = mutation.data as InvitationResponse & { signup_url: string };
    return <InviteSuccess data={data} onSendAnother={onSendAnother} />;
  }

  return (
    <div className="mx-auto max-w-2xl">
      <h1 className="text-3xl font-bold tracking-tight">Invite a client</h1>
      <p className="text-muted-foreground mt-2">
        Send a single-use signup link to a new client. Email delivery isn't built yet — you'll copy
        the link and send it to them yourself.
      </p>

      <Card className="mt-8">
        <CardHeader>
          <CardTitle>New invitation</CardTitle>
        </CardHeader>
        <form onSubmit={onSubmit}>
          <CardContent className="space-y-4">
            <div>
              <div className="flex items-center gap-2">
                <Label htmlFor="email">Client email</Label>
                <FieldHelp side="right">
                  The email of the person who'll be setting up the workspace. They'll see this email
                  pre-filled on the signup page.
                </FieldHelp>
              </div>
              <Input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="jane@acmecorp.com"
                className="mt-1"
              />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <Label htmlFor="tenant">Workspace name</Label>
                <FieldHelp side="right">
                  Shown to the client during signup. Typically the client company's name. Example:{' '}
                  <code>Acme Corp</code>.
                </FieldHelp>
              </div>
              <Input
                id="tenant"
                type="text"
                required
                minLength={1}
                maxLength={120}
                value={tenantName}
                onChange={(e) => setTenantName(e.target.value)}
                placeholder="Acme Corp"
                className="mt-1"
              />
            </div>
            {mutation.isError && (
              <FormError
                status={mutation.error?.status}
                detail={mutation.error?.detail}
                onRetry={() => mutation.reset()}
              />
            )}
          </CardContent>
          <CardFooter>
            <Button type="submit" variant="contrast" disabled={mutation.isPending}>
              <Send />
              {mutation.isPending ? 'Creating…' : 'Send invitation'}
            </Button>
          </CardFooter>
        </form>
      </Card>
    </div>
  );
}

function InviteSuccess({
  data,
  onSendAnother,
}: {
  // Narrowed: InvitationResponse.signup_url is string|null in general (null on
  // list responses), but this view is only rendered when signup_url is truthy.
  data: InvitationResponse & { signup_url: string };
  onSendAnother: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(data.signup_url);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div className="mx-auto max-w-2xl">
      <h1 className="text-3xl font-bold tracking-tight">Invitation created</h1>
      <Alert variant="success" className="mt-6">
        <CheckCircle2 />
        <AlertDescription>
          Invitation created for <span className="text-foreground font-medium">{data.email}</span>.
          Copy this URL and send it to them out-of-band:
        </AlertDescription>
      </Alert>
      <div className="mt-4 flex items-stretch gap-2">
        <code
          className="bg-card-muted text-foreground flex-1 rounded-md px-3 py-2 font-mono text-xs break-all"
          data-testid="invite-signup-url"
        >
          {data.signup_url}
        </code>
        <Button variant="outline" size="sm" onClick={onCopy}>
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <p className="text-muted-foreground mt-3 text-xs">
        Expires {new Date(data.expires_at).toLocaleString()}.
      </p>
      <div className="mt-6">
        <Button variant="outline" onClick={onSendAnother}>
          Send another invite
        </Button>
      </div>
    </div>
  );
}
