import type { ReactNode } from 'react';
import { Navigate } from 'react-router-dom';

import { Skeleton } from '@/components/ui/skeleton';

import { useAuth } from './useAuth';

/**
 * Route guard for uponai_admin-only pages. Redirects to `/` if the caller is
 * not authenticated or doesn't carry the uponai_admin role claim.
 * Role enforcement is also done server-side; this guard is purely for UX.
 *
 * The loading state renders OUTSIDE AppShell (this guard fires before the
 * AppShell layout mounts), so it owns the full-page chrome here.
 */
export function RequireAdmin({ children }: { children: ReactNode }) {
  const { isAuthenticated, isLoading, roles } = useAuth();

  if (isLoading) {
    return (
      <main className="text-foreground min-h-dvh">
        <div className="mx-auto flex max-w-md flex-col items-center px-6 py-24 text-center">
          <Skeleton className="mb-6 h-16 w-16 rounded-full" />
          <Skeleton className="h-4 w-40" />
        </div>
      </main>
    );
  }

  if (!isAuthenticated || !roles.includes('uponai_admin')) {
    return <Navigate to="/" replace />;
  }

  return <>{children}</>;
}
