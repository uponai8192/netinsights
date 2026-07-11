/**
 * Public signup page — the first impression for every new tenant. Reached
 * by clicking the magic link in an invitation email (today: out-of-band
 * delivery; the admin copies the link from InvitePage and sends manually).
 *
 * Phase 1.6b-ii-b refactor: branded onboarding aesthetic (full lockup logo,
 * welcome hero, Card-wrapped form) matching AnonymousLanding's pre-app
 * surface treatment. FormError replaces the prior audience-reframe failure
 * mode where the raw "signup failed: ${status} ${text}" string was rendered
 * to a brand-new user.
 *
 * Inline SignupApiError class so FormError can humanize 4xx/5xx responses.
 * Promoted to a shared util only if a third surface needs it (rule-of-three).
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';

import { FieldHelp } from '../components/FieldHelp';
import { FormError } from '../components/FormError';
import { Button } from '../components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Skeleton } from '../components/ui/skeleton';
import type { SignupInvitationDetails, SignupResponse } from '../types/api';

class SignupApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'SignupApiError';
    this.status = status;
    this.detail = detail;
  }
}

function extractDetail(text: string): string | null {
  if (!text) return null;
  try {
    const parsed: unknown = JSON.parse(text);
    if (
      parsed &&
      typeof parsed === 'object' &&
      'detail' in parsed &&
      typeof (parsed as { detail: unknown }).detail === 'string'
    ) {
      return (parsed as { detail: string }).detail;
    }
  } catch {
    // not JSON; fall through to raw text
  }
  return text;
}

type SignupInput = { name: string; password: string };

async function fetchInvitation(token: string): Promise<SignupInvitationDetails> {
  const res = await fetch(`/api/signup/${encodeURIComponent(token)}`);
  if (!res.ok) {
    const text = await res.text();
    throw new SignupApiError(res.status, extractDetail(text) ?? res.statusText ?? 'lookup failed');
  }
  return res.json();
}

async function submitSignup(token: string, input: SignupInput): Promise<SignupResponse> {
  const res = await fetch(`/api/signup/${encodeURIComponent(token)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) {
    const text = await res.text();
    throw new SignupApiError(res.status, extractDetail(text) ?? res.statusText ?? 'signup failed');
  }
  return res.json();
}

function InvalidInvitationView({ message }: { message: string }) {
  return (
    <main className="text-foreground min-h-dvh">
      <div className="mx-auto max-w-md px-6 py-24 text-center">
        <img
          src="/uponai-logo.png"
          alt="UponAI"
          width={64}
          height={64}
          className="mx-auto mb-6 h-16 w-16"
        />
        <Card className="bg-card-muted">
          <CardHeader>
            <CardTitle>Invitation not available</CardTitle>
            <CardDescription>{message}</CardDescription>
          </CardHeader>
          <CardFooter>
            <p className="text-muted-foreground text-xs">
              Ask your UponAI contact to send a new invitation.
            </p>
          </CardFooter>
        </Card>
      </div>
    </main>
  );
}

function LoadingView() {
  return (
    <main className="text-foreground min-h-dvh">
      <div className="mx-auto max-w-md px-6 py-24 text-center" data-testid="signup-loading">
        <Skeleton className="mx-auto mb-6 h-20 w-20 rounded-full" />
        <Skeleton className="mx-auto mb-3 h-8 w-48" />
        <Skeleton className="mx-auto h-4 w-64" />
      </div>
    </main>
  );
}

export function SignupPage() {
  const [searchParams] = useSearchParams();
  const token = searchParams.get('token');
  const navigate = useNavigate();

  const [name, setName] = useState('');
  const [password, setPassword] = useState('');

  const invitationQuery = useQuery<SignupInvitationDetails, SignupApiError>({
    queryKey: ['signup', token],
    queryFn: () => fetchInvitation(token!),
    enabled: !!token,
    retry: false,
  });

  const mutation = useMutation<SignupResponse, SignupApiError, SignupInput>({
    mutationFn: (input) => submitSignup(token!, input),
    onSuccess: () => {
      navigate('/?signup=success', { replace: true });
    },
  });

  if (!token) {
    return <InvalidInvitationView message="No invitation token in the URL." />;
  }
  if (invitationQuery.isLoading) {
    return <LoadingView />;
  }
  if (invitationQuery.isError) {
    const msg =
      invitationQuery.error.status === 404
        ? 'This invitation is invalid, has been used, or has expired.'
        : (invitationQuery.error.detail ?? 'Could not look up your invitation.');
    return <InvalidInvitationView message={msg} />;
  }

  const invitation = invitationQuery.data!;

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    mutation.mutate({ name, password });
  };

  return (
    <main className="text-foreground min-h-dvh">
      <div className="mx-auto max-w-md px-6 py-16 sm:py-24">
        <div className="text-center">
          <img
            src="/uponai-logo.png"
            alt="UponAI"
            width={80}
            height={80}
            className="mx-auto mb-6 h-20 w-20"
          />
          <h1 className="text-3xl font-bold tracking-tight">Welcome to UponAI</h1>
          <p className="text-muted-foreground mt-2">
            You're joining{' '}
            <span className="text-foreground font-medium">{invitation.tenant_name}</span> on the
            NetSapiens Migration Tool.
          </p>
        </div>

        <Card className="mt-8">
          <CardHeader>
            <CardTitle>Create your workspace</CardTitle>
            <CardDescription>Set a name and password so you can sign in.</CardDescription>
          </CardHeader>
          <form onSubmit={onSubmit}>
            <CardContent className="space-y-4">
              <div>
                <Label htmlFor="email">Email</Label>
                <Input
                  id="email"
                  type="email"
                  value={invitation.email}
                  readOnly
                  className="mt-1 cursor-not-allowed opacity-60"
                />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <Label htmlFor="name">Your name</Label>
                  <FieldHelp side="right">
                    What name should we show on this workspace? Used in confirmations and the audit
                    log.
                  </FieldHelp>
                </div>
                <Input
                  id="name"
                  type="text"
                  required
                  minLength={1}
                  maxLength={120}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Jane Smith"
                  className="mt-1"
                />
              </div>
              <div>
                <Label htmlFor="password">Password</Label>
                <Input
                  id="password"
                  type="password"
                  required
                  minLength={8}
                  maxLength={128}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="mt-1"
                />
                <p className="text-muted-foreground mt-1 text-xs">At least 8 characters.</p>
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
              <Button
                type="submit"
                variant="contrast"
                disabled={mutation.isPending}
                className="w-full"
              >
                {mutation.isPending ? 'Creating…' : 'Create my workspace'}
              </Button>
            </CardFooter>
          </form>
        </Card>

        <p className="text-muted-foreground mt-6 text-center text-xs">
          Invitation expires {new Date(invitation.expires_at).toLocaleString()}.
        </p>
      </div>
    </main>
  );
}
