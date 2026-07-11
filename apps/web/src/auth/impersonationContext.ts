/**
 * Phase 1.7.2 — React context object + useImpersonation hook.
 *
 * Split from ImpersonationProvider.tsx because Vite's React-refresh
 * plugin warns when a file exports both a component AND a non-component
 * (the hook). Keeping the Context object here lets the Provider file
 * stay a pure component module.
 */

import { createContext, useContext } from 'react';

import type { ImpersonationStatus } from './impersonation';

export interface ImpersonationContextValue {
  status: ImpersonationStatus;
  enter: (tenantId: string, tenantName: string, tenantSlug: string) => void;
  exit: () => void;
  /**
   * Request the first-write confirmation dialog if needed. Returns a
   * Promise that resolves true when the operator confirms (or
   * immediately if impersonation is inactive / already confirmed),
   * false if they cancel.
   */
  requestConfirm: () => Promise<boolean>;
}

export const ImpersonationCtx = createContext<ImpersonationContextValue | null>(null);

export function useImpersonation(): ImpersonationContextValue {
  const v = useContext(ImpersonationCtx);
  if (!v) {
    throw new Error('useImpersonation must be used within ImpersonationProvider');
  }
  return v;
}
