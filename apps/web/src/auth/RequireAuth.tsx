import type { ReactNode } from 'react';
import { Navigate } from 'react-router-dom';

import { Skeleton } from '@/components/ui/skeleton';

import { useAuth } from './useAuth';

/**
 * Route guard for any-authenticated-user pages. Redirects to `/` if the caller
 * is not authenticated. Role enforcement is also done server-side; this guard
 * is purely for UX.
 *
 * The loading state renders OUTSIDE AppShell (this guard fires before the
 * AppShell layout mounts), so it owns the full-page chrome here. Uses
 * shadcn semantic tokens; Skeleton mirrors the AnonymousLanding visual.
 */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { isAuthenticated, isLoading } = useAuth();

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

  if (!isAuthenticated) {
    return <Navigate to="/" replace />;
  }

  return <>{children}</>;
}
