/**
 * Global application chrome for authenticated routes.
 *
 * Wraps each protected page with a sticky top nav: UponAI logo (home link),
 * role-conditional nav links, and a user-menu dropdown. Applied at the route
 * level via a layout route in App.tsx (not per-page).
 *
 * Role gating: reads `roles` from useAuth (Auth0 custom claim). Server-side
 * enforcement is in the FastAPI routers; this is UX only.
 *
 * Mobile responsiveness: nav links remain visible at all viewport widths
 * for 1.6a. Hamburger / Sheet-based mobile drawer lands in 1.6b.
 */
import type { ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';

import { useImpersonation } from '@/auth/impersonationContext';
import { useAuth } from '@/auth/useAuth';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { cn } from '@/lib/cn';

import { ImpersonationBanner } from './ImpersonationBanner';

interface NavLink {
  to: string;
  label: string;
}

const TENANT_NAV: NavLink[] = [
  { to: '/credentials', label: 'Credentials' },
  { to: '/mappings', label: 'Mappings' },
  { to: '/source-domains', label: 'Source domains' },
  { to: '/users', label: 'Users' },
  { to: '/call-queues', label: 'Call queues' },
  { to: '/auto-attendants', label: 'Auto attendants' },
  { to: '/call-history', label: 'Call history' },
  { to: '/settings', label: 'Settings' },
];

const ADMIN_NAV: NavLink[] = [
  { to: '/admin/tenants', label: 'Tenants' },
  { to: '/admin/invite', label: 'Invite Client' },
];

function initialFromEmail(email: string | undefined): string {
  if (!email) return '?';
  return email.charAt(0).toUpperCase();
}

export function AppShell({ children }: { children: ReactNode }) {
  const { user, roles, logout } = useAuth();
  const { status: impersonation } = useImpersonation();
  const { pathname } = useLocation();
  const isAdmin = roles.includes('uponai_admin');
  // While impersonating, an admin sees the tenant nav (their working
  // surfaces map to tenant-scoped pages — credentials, mappings, etc.).
  // Without impersonation, admins see the admin-only nav. Tenants always
  // see the tenant nav.
  const isImpersonating = impersonation.kind === 'active';
  const nav = isAdmin && !isImpersonating ? ADMIN_NAV : TENANT_NAV;
  const initial = initialFromEmail(user?.email);

  return (
    // bg-background removed from this wrapper so the body's gradient shows
    // through. Subtle but load-bearing — without this, the gradient applied
    // to <body> would be covered everywhere AppShell renders.
    <div className="text-foreground min-h-dvh">
      {/* Impersonation banner sits ABOVE the brand strip and header so it's
          the first visual element on every page — unmissable when active. */}
      <ImpersonationBanner />
      {/* 2px UponAI Blue strip caps the page with a brand-color edge. */}
      <div className="bg-primary h-0.5 w-full" aria-hidden="true" />
      <header className="border-border bg-header/95 sticky top-0 z-40 border-b backdrop-blur">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-6 px-6">
          <Link to="/" className="flex items-center gap-3" aria-label="UponAI — Home">
            <img src="/uponai-mark.png" alt="UponAI" width={48} height={48} className="h-12 w-12" />
          </Link>
          <nav className="flex items-center gap-1" aria-label="Primary">
            {nav.map(({ to, label }) => {
              const active = pathname === to || pathname.startsWith(`${to}/`);
              return (
                <Link
                  key={to}
                  to={to}
                  aria-current={active ? 'page' : undefined}
                  className={cn(
                    'rounded-md px-3 py-2 text-sm font-medium transition-colors',
                    active
                      ? 'bg-primary/10 text-foreground'
                      : 'text-muted-foreground hover:bg-accent/50 hover:text-foreground',
                  )}
                >
                  {label}
                </Link>
              );
            })}
          </nav>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className="ring-offset-header hover:ring-primary/40 h-12 w-12 rounded-full transition-all duration-150 hover:scale-105 hover:ring-2 hover:ring-offset-2"
                aria-label="Open user menu"
              >
                <Avatar className="h-12 w-12">
                  <AvatarFallback className="bg-primary text-primary-foreground text-base">
                    {initial}
                  </AvatarFallback>
                </Avatar>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              <DropdownMenuLabel className="font-normal">
                <p className="text-muted-foreground text-xs">Signed in as</p>
                <p className="truncate text-sm">{user?.email ?? 'Unknown'}</p>
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onClick={() => logout()}>Sign out</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-6 py-8">{children}</main>
    </div>
  );
}
