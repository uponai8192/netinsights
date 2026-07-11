/**
 * Phase 1.7.2 — React context for admin impersonation.
 *
 * Wraps the imperative impersonation.ts module in a useState/useEffect
 * shell so the banner, RequireTenantUser, and the first-write confirm
 * dialog can read consistent state via useImpersonation().
 *
 * Why a provider at all (vs. all components calling loadImpersonation
 * directly)? Two reasons: (1) loadImpersonation has a teardown side-
 * effect on mismatch/expiry, and we want exactly one consumer triggering
 * it per page load; (2) the first-write confirm dialog needs to render
 * exactly once at the app root and be reachable from any component via
 * an async requestConfirm() promise.
 */

import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import {
  enterImpersonation as _enter,
  exitImpersonation as _exit,
  type ImpersonationStatus,
  installImpersonationBridge,
  loadImpersonation,
  markConfirmed as _markConfirmed,
  uninstallImpersonationBridge,
} from './impersonation';
import { ImpersonationCtx, type ImpersonationContextValue } from './impersonationContext';

/**
 * Re-evaluation cadence for TTL expiry. 60s is fine — the TTL is 2h
 * and the operator's actions also trigger re-eval via http.ts requests.
 * The interval mostly catches the "tab open, no activity" case.
 */
const REVALIDATE_INTERVAL_MS = 60_000;

interface PendingConfirm {
  resolve: (confirmed: boolean) => void;
}

export function ImpersonationProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<ImpersonationStatus>(() => loadImpersonation());
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  // Hold the latest status in a ref so the bridge callbacks (which are
  // installed once) always read the freshest value without resubscribing.
  // Updated in a layout effect rather than inline-during-render — the
  // react-hooks lint rule forbids ref mutation during render, and the
  // bridge is only invoked from user-triggered fetches which happen
  // long after commit.
  const statusRef = useRef(status);
  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  // Periodic TTL re-check. loadImpersonation mutates storage on teardown,
  // so we propagate to React state if the kind flipped.
  useEffect(() => {
    const t = window.setInterval(() => {
      setStatus((prev) => {
        const next = loadImpersonation();
        if (next.kind === prev.kind && next.kind === 'active' && prev.kind === 'active') {
          // Avoid noisy re-renders when nothing material changed.
          if (next.ctx.confirmed === prev.ctx.confirmed) return prev;
        }
        return next;
      });
    }, REVALIDATE_INTERVAL_MS);
    return () => window.clearInterval(t);
  }, []);

  const enter = useCallback((tenantId: string, tenantName: string, tenantSlug: string) => {
    _enter(tenantId, tenantName, tenantSlug);
    setStatus(loadImpersonation());
  }, []);

  const exit = useCallback(() => {
    _exit();
    setStatus({ kind: 'inactive' });
  }, []);

  const requestConfirm = useCallback((): Promise<boolean> => {
    const s = statusRef.current;
    if (s.kind !== 'active') return Promise.resolve(true);
    if (s.ctx.confirmed) return Promise.resolve(true);
    return new Promise<boolean>((resolve) => {
      setPendingConfirm({ resolve });
    });
  }, []);

  // Install the http.ts bridge ONCE for the app lifetime. The callbacks
  // read statusRef so they always see fresh values.
  useEffect(() => {
    installImpersonationBridge(() => {
      const s = statusRef.current;
      return s.kind === 'active' ? s.ctx.tenantId : null;
    }, requestConfirm);
    return () => {
      uninstallImpersonationBridge();
    };
  }, [requestConfirm]);

  const handleConfirm = useCallback(
    (confirmed: boolean) => {
      if (confirmed) {
        _markConfirmed();
        setStatus((prev) =>
          prev.kind === 'active' ? { ...prev, ctx: { ...prev.ctx, confirmed: true } } : prev,
        );
      }
      pendingConfirm?.resolve(confirmed);
      setPendingConfirm(null);
    },
    [pendingConfirm],
  );

  const value = useMemo<ImpersonationContextValue>(
    () => ({ status, enter, exit, requestConfirm }),
    [status, enter, exit, requestConfirm],
  );

  return (
    <ImpersonationCtx.Provider value={value}>
      {children}
      {pendingConfirm &&
        status.kind === 'active' &&
        // 2026-06-02: portal into document.body so the dialog escapes
        // any sibling Radix dialog's focus trap + overlay. Live-surfaced
        // when an operator opened MigrationTriggerDialog (a Radix
        // AlertDialog) and clicking Start triggered this gate — the
        // button rendered visually but Radix's overlay (also portaled
        // to body) was capturing clicks because ConfirmDialog was
        // rendered inside the React tree at the same nesting depth as
        // the AlertDialog trigger, so its z-index couldn't escape its
        // parent stacking context.
        typeof document !== 'undefined' &&
        createPortal(
          <ConfirmDialog
            tenantName={status.ctx.tenantName}
            onConfirm={() => handleConfirm(true)}
            onCancel={() => handleConfirm(false)}
          />,
          document.body,
        )}
    </ImpersonationCtx.Provider>
  );
}

// ----- session-level first-write confirm dialog -----------------------------
//
// Intentionally not a Radix Dialog — we want this to be impossible to
// dismiss via Escape or outside-click. Renders a full-screen modal with
// only the two explicit buttons. The wording is precise: "act on behalf
// of" matches the audit-log semantics, not "write to the source platform"
// (preflight reads from source; the write is to OUR DB on the tenant's
// behalf).

function ConfirmDialog({
  tenantName,
  onConfirm,
  onCancel,
}: {
  tenantName: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    // 2026-06-02: `pointer-events-auto` is load-bearing. When this
    // dialog is shown over a Radix AlertDialog (e.g., the migration
    // trigger flow), Radix's DismissableLayer sets
    // `document.body.style.pointer-events = "none"` to enforce the
    // outside-content click block. Our portal mounts this div as a
    // body-level sibling, so it inherits that pointer-events: none and
    // every button click silently no-ops. The explicit auto on our own
    // overlay restores click handling for our buttons.
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="impersonation-confirm-title"
      className="pointer-events-auto fixed inset-0 z-[100] flex items-center justify-center bg-black/60"
      data-testid="impersonation-confirm-dialog"
    >
      <div className="bg-background mx-4 max-w-md rounded-lg border p-6 shadow-lg">
        <h2 id="impersonation-confirm-title" className="text-lg font-semibold">
          Confirm tenant context
        </h2>
        <p className="text-muted-foreground mt-3 text-sm">
          You are about to act on behalf of <span className="font-semibold">{tenantName}</span>. All
          writes will be attributed to you, acting as them, and recorded in the audit log.
        </p>
        <p className="text-muted-foreground mt-3 text-xs">
          This confirmation appears once per impersonation session. Destructive operations (live
          migration) will still require a separate per-action confirmation.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className="border-input bg-background hover:bg-accent rounded-md border px-4 py-2 text-sm"
            data-testid="impersonation-confirm-cancel"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className="bg-primary text-primary-foreground hover:bg-primary/90 rounded-md px-4 py-2 text-sm font-medium"
            data-testid="impersonation-confirm-accept"
          >
            Confirm and continue
          </button>
        </div>
      </div>
    </div>
  );
}
