/**
 * Home page — public route that branches by authentication state.
 *
 * Unauthenticated: minimal sign-in landing (logo + product tagline + Sign in
 * button). Renders WITHOUT AppShell — there's no nav to show when signed out.
 *
 * Authenticated: AppShell-wrapped welcome dashboard.
 *   - tenant_user: three setup-status cards (Credentials, Mappings, Settings)
 *     querying the existing APIs to show "0 of 2 configured" / "N defined"
 *     state with CTAs to navigate to the relevant page.
 *   - uponai_admin: single "Invite a new client" card; no tenant-data cards.
 *
 * Setup-status cards use TanStack Query (eager); cache shared with the
 * destination pages so a back-navigation here reflects the latest state.
 *
 * Audience reframe: copy avoids NetSapiens jargon. Hero says "Set up your
 * migration in three steps. Each step is independent — work through them
 * in any order." which communicates the peer-concerns model.
 */
import { useQuery } from '@tanstack/react-query';
import { ArrowLeftRight, CheckCircle2, KeyRound, Settings as SettingsIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';

import { listCredentials, type Credential } from '@/api/credentials';
import { listMappings, type DomainMapping } from '@/api/domainMappings';
import { getTenantSettings } from '@/api/tenantSettings';
import { useAuth } from '@/auth/useAuth';
import { AppShell } from '@/components/AppShell';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { humanizeError } from '@/lib/humanizeError';

interface SetupStatusCardProps {
  icon: ReactNode;
  title: string;
  description: string;
  status: { kind: 'loading' } | { kind: 'ready'; text: string } | { kind: 'error'; text: string };
  cta: { label: string; href: string };
  configured: boolean;
}

function SetupStatusCard({
  icon,
  title,
  description,
  status,
  cta,
  configured,
}: SetupStatusCardProps) {
  return (
    <Card className="hover:border-primary/30 relative flex flex-col transition-all duration-200 hover:-translate-y-0.5 hover:shadow-lg active:translate-y-0">
      {configured && (
        <CheckCircle2
          data-testid="card-configured-badge"
          className="text-success absolute top-4 right-4 h-5 w-5"
          aria-label="Configured"
        />
      )}
      <CardHeader>
        <div className="text-primary mb-2" data-testid="card-icon">
          {icon}
        </div>
        <CardTitle className="text-lg">{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="flex-1">
        {status.kind === 'loading' && <Skeleton className="h-4 w-40" />}
        {status.kind === 'ready' && <p className="text-muted-foreground text-sm">{status.text}</p>}
        {status.kind === 'error' && <p className="text-destructive text-sm">{status.text}</p>}
      </CardContent>
      <CardFooter>
        <Button asChild variant="outline" className="w-full">
          <Link to={cta.href}>{cta.label}</Link>
        </Button>
      </CardFooter>
    </Card>
  );
}

function credentialsStatusText(creds: Credential[]): string {
  const hasSource = creds.some((c) => c.role === 'source');
  const hasDest = creds.some((c) => c.role === 'destination');
  if (hasSource && hasDest) return 'Source and destination credentials configured.';
  if (hasSource) return 'Source configured. Add destination next.';
  if (hasDest) return 'Destination configured. Add source next.';
  return '0 of 2 configured.';
}

function mappingsStatusText(mappings: DomainMapping[]): string {
  if (mappings.length === 0) return 'No mappings defined yet.';
  if (mappings.length === 1) return '1 domain mapping defined.';
  return `${mappings.length} domain mappings defined.`;
}

// The default_user_password always has a value (system default `Welcome1`
// until overridden), so this card is always in a "ready" state. Surfacing
// a "still using default" hint requires a backend `is_default` flag —
// deferred to a later phase.
const SETTINGS_STATUS_TEXT = 'Default user password set.';

function firstName(
  user: { given_name?: string; name?: string; email?: string } | undefined,
): string {
  if (!user) return 'there';
  if (user.given_name) return user.given_name;
  if (user.name) {
    const first = user.name.split(' ')[0];
    if (first) return first;
  }
  if (user.email) return user.email.split('@')[0];
  return 'there';
}

function SignupSuccessBanner() {
  const [params, setParams] = useSearchParams();
  if (params.get('signup') !== 'success') return null;
  return (
    <div className="border-success/40 bg-success/10 text-success mb-6 flex items-start justify-between gap-4 rounded-md border p-4">
      <p className="text-sm">Signup complete — please log in with your new credentials.</p>
      <button
        onClick={() => {
          const next = new URLSearchParams(params);
          next.delete('signup');
          setParams(next, { replace: true });
        }}
        className="border-success/40 hover:bg-success/20 rounded-md border px-2 py-1 text-xs"
      >
        Dismiss
      </button>
    </div>
  );
}

function TenantWelcome() {
  const { user, getAccessTokenSilently } = useAuth();

  const credentialsQuery = useQuery({
    queryKey: ['credentials'],
    queryFn: () => listCredentials(getAccessTokenSilently),
  });
  const mappingsQuery = useQuery({
    queryKey: ['mappings'],
    queryFn: () => listMappings(getAccessTokenSilently),
  });
  const settingsQuery = useQuery({
    queryKey: ['tenant-settings'],
    queryFn: () => getTenantSettings(getAccessTokenSilently),
  });

  const credentialsStatus = credentialsQuery.isPending
    ? ({ kind: 'loading' } as const)
    : credentialsQuery.isError
      ? ({
          kind: 'error',
          text: humanizeError(
            (credentialsQuery.error as { status?: number } | undefined)?.status,
            undefined,
            'page',
          ).message,
        } as const)
      : ({ kind: 'ready', text: credentialsStatusText(credentialsQuery.data ?? []) } as const);

  const mappingsStatus = mappingsQuery.isPending
    ? ({ kind: 'loading' } as const)
    : mappingsQuery.isError
      ? ({
          kind: 'error',
          text: humanizeError(
            (mappingsQuery.error as { status?: number } | undefined)?.status,
            undefined,
            'page',
          ).message,
        } as const)
      : ({ kind: 'ready', text: mappingsStatusText(mappingsQuery.data ?? []) } as const);

  const settingsStatus = settingsQuery.isPending
    ? ({ kind: 'loading' } as const)
    : settingsQuery.isError
      ? ({
          kind: 'error',
          text: humanizeError(
            (settingsQuery.error as { status?: number } | undefined)?.status,
            undefined,
            'page',
          ).message,
        } as const)
      : ({ kind: 'ready', text: SETTINGS_STATUS_TEXT } as const);

  return (
    <>
      <section>
        <h1 className="text-3xl font-bold tracking-tight">Welcome, {firstName(user)}.</h1>
        <p className="text-muted-foreground mt-2">
          Set up your migration in three steps. Each step is independent — work through them in any
          order.
        </p>
      </section>
      <section className="mt-8 grid gap-4 md:grid-cols-3">
        <SetupStatusCard
          icon={<KeyRound className="h-8 w-8" />}
          title="Credentials"
          description="NetSapiens API credentials for your source and destination platforms."
          status={credentialsStatus}
          cta={{ label: 'Manage credentials', href: '/credentials' }}
          configured={
            !!credentialsQuery.data?.some((c) => c.role === 'source') &&
            !!credentialsQuery.data?.some((c) => c.role === 'destination')
          }
        />
        <SetupStatusCard
          icon={<ArrowLeftRight className="h-8 w-8" />}
          title="Mappings"
          description="Which source domains move to which destination domains."
          status={mappingsStatus}
          cta={{ label: 'Manage mappings', href: '/mappings' }}
          configured={(mappingsQuery.data?.length ?? 0) > 0}
        />
        <SetupStatusCard
          icon={<SettingsIcon className="h-8 w-8" />}
          title="Settings"
          description="Workspace settings that apply to every migration you run."
          status={settingsStatus}
          cta={{ label: 'Configure', href: '/settings' }}
          configured={!settingsQuery.isPending && !settingsQuery.isError}
        />
      </section>
    </>
  );
}

function AdminWelcome() {
  const { user } = useAuth();
  return (
    <>
      <section className="text-center">
        <h1 className="text-3xl font-bold tracking-tight">Welcome, {firstName(user)}.</h1>
        <p className="text-muted-foreground mt-2">
          Invite client tenants and manage their migrations.
        </p>
      </section>
      <div className="mx-auto mt-8 max-w-md">
        <Card className="flex flex-col">
          <CardHeader>
            <CardTitle>Invite a new client</CardTitle>
            <CardDescription>
              Send a magic-link invitation. The client signs up and gets their own workspace.
            </CardDescription>
          </CardHeader>
          <CardFooter className="mt-auto">
            <Button asChild className="w-full">
              <Link to="/admin/invite">Send invite</Link>
            </Button>
          </CardFooter>
        </Card>
      </div>
    </>
  );
}

function AnonymousLanding() {
  const { login } = useAuth();
  return (
    // bg-background removed so the body gradient (from 1.6b-iii fix-up) shows
    // through across all auth-flow surfaces, not just AppShell-wrapped routes.
    <main className="text-foreground min-h-dvh">
      <div className="mx-auto max-w-md px-6 py-24 text-center">
        <img
          src="/uponai-logo.png"
          alt="UponAI"
          width={80}
          height={80}
          className="mx-auto mb-8 h-20 w-20"
        />
        <h1 className="text-3xl font-bold tracking-tight">NetSapiens Migration Tool</h1>
        <p className="text-muted-foreground mt-3">
          Move a NetSapiens tenant from one platform to another, safely.
        </p>
        <Button onClick={() => login()} size="lg" className="mt-8 w-full">
          Sign in
        </Button>
      </div>
    </main>
  );
}

export function HomePage() {
  const { isAuthenticated, isLoading, roles } = useAuth();

  if (isLoading) {
    return (
      <main className="text-foreground min-h-dvh">
        <div className="mx-auto max-w-md px-6 py-24 text-center">
          <Skeleton className="mx-auto h-20 w-20 rounded-full" />
          <Skeleton className="mx-auto mt-8 h-8 w-64" />
        </div>
      </main>
    );
  }

  if (!isAuthenticated) {
    return <AnonymousLanding />;
  }

  const isAdmin = roles.includes('uponai_admin');
  return (
    <AppShell>
      <SignupSuccessBanner />
      {isAdmin ? <AdminWelcome /> : <TenantWelcome />}
    </AppShell>
  );
}
