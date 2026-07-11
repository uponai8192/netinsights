/**
 * Phase 1.7.2 — unit tests for the impersonation state module.
 *
 * Three security-critical behaviors under test:
 *
 *  1. Intent-token mismatch (window.name differs from sessionStorage)
 *     ⇒ tear down + return mismatched. This is the Duplicate Tab /
 *     session-restore safety net.
 *  2. TTL expiry (>2h since enteredAt) ⇒ tear down + return expired.
 *  3. Confirmed flag MUST reset on each enter() — re-entering a context
 *     that was previously confirmed in another session must not skip
 *     the first-write gate.
 *
 * sessionStorage and window.name are real (jsdom provides both); we
 * reset them in beforeEach so tests don't pollute each other.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  enterImpersonation,
  exitImpersonation,
  _internals,
  loadImpersonation,
  markConfirmed,
} from './impersonation';

const TENANT_ID = '11111111-1111-1111-1111-111111111111';
const TENANT_NAME = 'AxtelConsulting';
const TENANT_SLUG = 'axtel';

beforeEach(() => {
  sessionStorage.clear();
  window.name = '';
});

afterEach(() => {
  sessionStorage.clear();
  window.name = '';
  vi.useRealTimers();
});

describe('loadImpersonation', () => {
  it('returns inactive when sessionStorage is empty', () => {
    expect(loadImpersonation()).toEqual({ kind: 'inactive' });
  });

  it('returns active immediately after enter() — same tab, fresh state', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    const status = loadImpersonation();
    expect(status.kind).toBe('active');
    if (status.kind !== 'active') return; // type narrow
    expect(status.ctx.tenantId).toBe(TENANT_ID);
    expect(status.ctx.tenantName).toBe(TENANT_NAME);
    expect(status.ctx.tenantSlug).toBe(TENANT_SLUG);
    expect(status.ctx.confirmed).toBe(false);
  });

  it('returns mismatched when window.name differs from stored intent token', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    // Simulate Duplicate Tab: sessionStorage carries the token, but
    // window.name is empty (Chrome doesn't copy it on Duplicate).
    window.name = '';
    const status = loadImpersonation();
    expect(status.kind).toBe('mismatched');
    if (status.kind !== 'mismatched') return;
    expect(status.previous.tenantId).toBe(TENANT_ID);
    // Side effect: storage is torn down so a second call returns inactive.
    expect(loadImpersonation()).toEqual({ kind: 'inactive' });
  });

  it('returns mismatched when window.name carries a different token', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    // Programmatic mutation, attacker scenario, or buggy script.
    window.name = 'totally-different-token';
    expect(loadImpersonation().kind).toBe('mismatched');
  });

  it('returns expired when entered_at is older than the TTL', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    // Backdate the timestamp past the 2h TTL.
    const longAgo = new Date(Date.now() - _internals.TTL_MS - 1000).toISOString();
    sessionStorage.setItem(_internals.KEY_ENTERED_AT, longAgo);
    const status = loadImpersonation();
    expect(status.kind).toBe('expired');
    if (status.kind !== 'expired') return;
    expect(status.previous.tenantId).toBe(TENANT_ID);
    // Side effect: storage torn down.
    expect(loadImpersonation()).toEqual({ kind: 'inactive' });
  });

  it('treats a missing enteredAt as expired (safer than honoring unknown-age)', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    sessionStorage.removeItem(_internals.KEY_ENTERED_AT);
    expect(loadImpersonation().kind).toBe('expired');
  });

  it('treats a malformed enteredAt as expired', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    sessionStorage.setItem(_internals.KEY_ENTERED_AT, 'not-a-date');
    expect(loadImpersonation().kind).toBe('expired');
  });

  it('honors entries just inside the TTL (boundary check)', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    // 5 seconds inside the window — should still be active.
    const justInside = new Date(Date.now() - _internals.TTL_MS + 5000).toISOString();
    sessionStorage.setItem(_internals.KEY_ENTERED_AT, justInside);
    expect(loadImpersonation().kind).toBe('active');
  });

  it('returns active with confirmed=true after markConfirmed()', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    markConfirmed();
    const status = loadImpersonation();
    if (status.kind !== 'active') throw new Error('expected active');
    expect(status.ctx.confirmed).toBe(true);
  });
});

describe('enterImpersonation', () => {
  it('writes all sessionStorage keys + window.name', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    expect(sessionStorage.getItem(_internals.KEY_TENANT_ID)).toBe(TENANT_ID);
    expect(sessionStorage.getItem(_internals.KEY_TENANT_NAME)).toBe(TENANT_NAME);
    expect(sessionStorage.getItem(_internals.KEY_TENANT_SLUG)).toBe(TENANT_SLUG);
    expect(sessionStorage.getItem(_internals.KEY_ENTERED_AT)).not.toBeNull();
    expect(sessionStorage.getItem(_internals.KEY_INTENT_TOKEN)).not.toBeNull();
    expect(window.name).toBe(sessionStorage.getItem(_internals.KEY_INTENT_TOKEN));
  });

  it('resets confirmed flag on re-entry, even when previously confirmed', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    markConfirmed();
    // Re-enter (could be same tenant, could be different) — must re-gate.
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    const status = loadImpersonation();
    if (status.kind !== 'active') throw new Error('expected active');
    expect(status.ctx.confirmed).toBe(false);
  });

  it('mints a fresh intent token on each enter (no reuse across sessions)', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    const firstToken = sessionStorage.getItem(_internals.KEY_INTENT_TOKEN);
    exitImpersonation();
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    const secondToken = sessionStorage.getItem(_internals.KEY_INTENT_TOKEN);
    expect(firstToken).not.toBe(secondToken);
  });
});

describe('exitImpersonation', () => {
  it('clears all keys and window.name', () => {
    enterImpersonation(TENANT_ID, TENANT_NAME, TENANT_SLUG);
    exitImpersonation();
    expect(sessionStorage.getItem(_internals.KEY_TENANT_ID)).toBeNull();
    expect(sessionStorage.getItem(_internals.KEY_INTENT_TOKEN)).toBeNull();
    expect(window.name).toBe('');
    expect(loadImpersonation()).toEqual({ kind: 'inactive' });
  });
});
