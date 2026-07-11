/**
 * Phase 1.7.2 — admin-only tenant selector for impersonation entry.
 *
 * Lists every impersonatable tenant (active + non-deleted, per the
 * backend GET /api/admin/tenants endpoint). Clicking "Enter" stores
 * the tenant in sessionStorage + window.name via the impersonation
 * module, then navigates to /credentials so the operator lands on a
 * tenant page with the banner active and the persistent context
 * established.
 */

import { useQuery } from '@tanstack/react-query';
import { Building2, LogIn, Loader2 } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

import { type AdminTenantRow, listAdminTenants } from '../api/adminTenants';
import { useImpersonation } from '../auth/impersonationContext';
import { useAuth } from '../auth/useAuth';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Skeleton } from '../components/ui/skeleton';

export function AdminTenantsPage() {
  const { getAccessTokenSilently } = useAuth();
  const { enter, status } = useImpersonation();
  const navigate = useNavigate();

  const tenantsQuery = useQuery<AdminTenantRow[], Error>({
    queryKey: ['admin-tenants'],
    queryFn: () => listAdminTenants(getAccessTokenSilently),
  });

  const handleEnter = (t: AdminTenantRow) => {
    enter(t.id, t.name, t.slug);
    // Land on a tenant-scoped page so the operator immediately sees
    // they're inside the tenant's workspace, not a generic admin view.
    navigate('/source-domains');
  };

  return (
    <div className="mx-auto max-w-3xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">Tenants</h1>
      </div>
      <p className="text-muted-foreground mt-2">
        Enter a tenant's workspace to operate as them. Every action is audit-logged with your real
        identity and the impersonated tenant. The banner above the page chrome shows the active
        context until you exit.
      </p>

      {status.kind === 'active' && (
        <Alert className="mt-4">
          <AlertTitle>Already impersonating</AlertTitle>
          <AlertDescription>
            You are currently acting as <strong>{status.ctx.tenantName}</strong>. Exit via the
            banner first, or choose a different tenant below to switch.
          </AlertDescription>
        </Alert>
      )}

      <div className="mt-6 space-y-2">
        {tenantsQuery.isLoading && <LoadingRows />}
        {tenantsQuery.isError && (
          <Alert variant="destructive">
            <AlertTitle>Couldn't load tenants</AlertTitle>
            <AlertDescription className="font-mono text-xs">
              {tenantsQuery.error.message}
            </AlertDescription>
          </Alert>
        )}
        {tenantsQuery.data?.length === 0 && (
          <Card data-testid="empty-state-no-tenants">
            <CardContent className="flex flex-col items-center gap-3 p-12 text-center">
              <Building2 className="text-muted-foreground h-12 w-12" />
              <div>
                <h3 className="text-lg font-semibold">No tenants</h3>
                <p className="text-muted-foreground mt-1 text-sm">
                  No active tenants exist yet. Invite a client to create one.
                </p>
              </div>
            </CardContent>
          </Card>
        )}
        {tenantsQuery.data?.map((t) => (
          <TenantRow
            key={t.id}
            tenant={t}
            onEnter={() => handleEnter(t)}
            isCurrent={status.kind === 'active' && status.ctx.tenantId === t.id}
          />
        ))}
      </div>
    </div>
  );
}

function TenantRow({
  tenant,
  onEnter,
  isCurrent,
}: {
  tenant: AdminTenantRow;
  onEnter: () => void;
  isCurrent: boolean;
}) {
  return (
    <Card
      data-testid="admin-tenant-row"
      data-tenant-id={tenant.id}
      className="hover:border-primary/30 transition-all duration-200"
    >
      <CardContent className="flex items-center justify-between gap-4 p-4">
        <div className="min-w-0">
          <h3 className="text-foreground font-medium">{tenant.name}</h3>
          <p className="text-muted-foreground mt-1 font-mono text-xs">{tenant.slug}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {isCurrent ? (
            <Badge variant="secondary">Active</Badge>
          ) : (
            <Button size="sm" onClick={onEnter} data-testid="admin-tenant-enter">
              <LogIn className="mr-1 h-3 w-3" />
              Enter
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function LoadingRows() {
  return (
    <div className="space-y-2" data-testid="admin-tenants-loading">
      {[0, 1, 2].map((i) => (
        <Card key={i}>
          <CardContent className="p-4">
            <Skeleton className="h-5 w-48" />
            <Skeleton className="mt-2 h-4 w-32" />
          </CardContent>
        </Card>
      ))}
      <Loader2 className="hidden" />
    </div>
  );
}
