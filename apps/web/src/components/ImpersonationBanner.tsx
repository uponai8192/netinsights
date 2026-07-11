/**
 * Phase 1.7.2 — non-dismissible "acting as TENANT" banner.
 *
 * Renders at the very top of every authenticated layout when impersonation
 * is active, expired, or mismatched. No close button — the only way out
 * is the Exit button (clears the context) or actively re-entering via
 * the admin selector. The full-width amber/red stripe is the visual
 * fail-safe for the catastrophic failure mode: operator forgets they're
 * acting on a customer's phone system.
 *
 * Three rendered states:
 *  - active    → amber stripe with tenant name + slug + Exit button
 *  - expired   → red stripe with "Re-enter to continue" CTA
 *  - mismatched → red stripe with "Tab carried stale context — cleared"
 *  - inactive  → renders nothing
 */

import { AlertTriangle, LogOut } from 'lucide-react';
import { Link } from 'react-router-dom';

import { useImpersonation } from '@/auth/impersonationContext';

export function ImpersonationBanner() {
  const { status, exit } = useImpersonation();

  if (status.kind === 'inactive') return null;

  if (status.kind === 'active') {
    return (
      <div
        role="status"
        aria-live="polite"
        data-testid="impersonation-banner"
        data-impersonation-state="active"
        className="sticky top-0 z-50 flex items-center justify-between gap-4 bg-amber-500 px-6 py-2 text-amber-950 shadow-md"
      >
        <div className="flex items-center gap-2 text-sm font-medium">
          <AlertTriangle className="h-4 w-4" />
          <span>
            You are acting as <span className="font-bold">{status.ctx.tenantName}</span>
            {status.ctx.tenantSlug && (
              <span className="font-mono text-xs"> ({status.ctx.tenantSlug})</span>
            )}
            . Writes attributed to you.
          </span>
        </div>
        <button
          type="button"
          onClick={exit}
          className="flex items-center gap-1 rounded-md bg-amber-950 px-3 py-1 text-xs font-medium text-amber-50 hover:bg-amber-900"
          data-testid="impersonation-exit"
        >
          <LogOut className="h-3 w-3" />
          Exit impersonation
        </button>
      </div>
    );
  }

  // expired or mismatched — both teardown states with a re-enter CTA.
  const reason =
    status.kind === 'expired'
      ? `Impersonation of ${status.previous.tenantName} expired (2h limit). Re-enter to continue.`
      : `This tab carried impersonation state from another tab or session and has been cleared. Re-enter ${status.previous.tenantName} to continue.`;

  return (
    <div
      role="alert"
      aria-live="assertive"
      data-testid="impersonation-banner"
      data-impersonation-state={status.kind}
      className="sticky top-0 z-50 flex items-center justify-between gap-4 bg-red-600 px-6 py-2 text-red-50 shadow-md"
    >
      <div className="flex items-center gap-2 text-sm font-medium">
        <AlertTriangle className="h-4 w-4" />
        <span>{reason}</span>
      </div>
      <Link
        to="/admin/tenants"
        className="rounded-md bg-red-950 px-3 py-1 text-xs font-medium hover:bg-red-900"
        onClick={exit}
        data-testid="impersonation-reenter"
      >
        Choose tenant
      </Link>
    </div>
  );
}
