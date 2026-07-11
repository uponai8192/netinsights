import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';

import { Button } from '@/components/ui/button';
import { Card, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card';

import { useImpersonation } from './impersonationContext';
import { useAuth } from './useAuth';

/**
 * Route guard for tenant_user-only pages. Unlike RequireAdmin (which redirects),
 * this renders an in-place AccessDenied view when an authenticated user lacks
 * the tenant_user role — typical case: an admin navigates directly to a tenant
 * route. Redirecting an already-signed-in user would feel like session loss.
 *
 * Phase 1.7.2 — admins are now permitted through this guard ONLY when an
 * impersonation context is active. The server-side require_role widening
 * mirrors this: an admin without a valid X-Acting-Tenant still 403s on
 * tenant-scoped routes. The AccessDenied view for admins points them at
 * the tenant selector instead of just dead-ending.
 *
 * RequireAuth above this catches the unauthenticated case via Auth0 redirect.
 * RequireTenantUser only handles "authenticated but wrong role / no
 * impersonation context."
 *
 * Copy matches humanizeError's 403/tenant branch so the client-gate message
 * is identical to server-403 messages.
 */
export function RequireTenantUser({ children }: { children: ReactNode }) {
  const { isLoading, roles } = useAuth();
  const { status } = useImpersonation();

  if (isLoading) {
    return (
      <div className="mx-auto max-w-md py-16">
        <p className="text-muted-foreground">Loading…</p>
      </div>
    );
  }

  const isTenantUser = roles.includes('tenant_user');
  const isAdminImpersonating = roles.includes('uponai_admin') && status.kind === 'active';

  if (!isTenantUser && !isAdminImpersonating) {
    return <AccessDenied isAdmin={roles.includes('uponai_admin')} />;
  }

  return <>{children}</>;
}

function AccessDenied({ isAdmin }: { isAdmin: boolean }) {
  return (
    <div className="mx-auto max-w-md py-12">
      <img
        src="/uponai-logo.png"
        alt="UponAI"
        width={64}
        height={64}
        className="mx-auto mb-6 h-16 w-16"
      />
      <Card className="bg-card-muted">
        <CardHeader className="text-center">
          <CardTitle>{isAdmin ? 'Choose a tenant first' : 'Client account required'}</CardTitle>
          <CardDescription>
            {isAdmin
              ? "This page operates within a tenant's workspace. Pick a tenant to enter, then this page will show that tenant's data."
              : 'This page is only available to client accounts. As an administrator, you can manage invitations and workspace setup.'}
          </CardDescription>
        </CardHeader>
        <CardFooter>
          <Button asChild className="w-full">
            <Link to={isAdmin ? '/admin/tenants' : '/'}>
              {isAdmin ? 'Choose tenant' : 'Go to dashboard'}
            </Link>
          </Button>
        </CardFooter>
      </Card>
    </div>
  );
}
