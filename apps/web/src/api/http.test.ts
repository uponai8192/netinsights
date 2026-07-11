/**
 * Phase 1.7.2 — http.ts impersonation-signal tests.
 *
 * Two behaviors under test:
 *  1. X-Acting-Tenant header is injected when the impersonation bridge
 *     reports an active tenant — and omitted when inactive. The header
 *     is the entire wire signal the backend uses to honor impersonation,
 *     so a regression here silently re-confines admins to their own
 *     (empty) scope.
 *  2. Mutating verbs (POST/PATCH/PUT/DELETE) await the first-write
 *     confirm gate; GET/HEAD/OPTIONS do not. A cancelled confirmation
 *     surfaces as a 412 ApiError, never a silent no-op (which could
 *     mask a UX bug).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { installImpersonationBridge, uninstallImpersonationBridge } from '../auth/impersonation';

import { makeRequest } from './http';

class TestError extends Error {
  // Plain fields (not constructor parameter properties) because tsconfig
  // sets erasableSyntaxOnly, which forbids the `public x: T` shorthand
  // — it would require emit transformation rather than pure erasure.
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(TestError);
const getToken = () => Promise.resolve('test-token');

interface FetchCall {
  url: string;
  init?: RequestInit;
}

let calls: FetchCall[] = [];

function installFetch(handler: (call: FetchCall) => Response | Promise<Response>) {
  calls = [];
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    return handler({ url: String(url), init });
  }) as unknown as typeof fetch;
}

function okJsonResponse(body: unknown = {}): Response {
  return {
    ok: true,
    status: 200,
    statusText: '',
    text: () => Promise.resolve(JSON.stringify(body)),
    json: () => Promise.resolve(body),
  } as Response;
}

beforeEach(() => {
  uninstallImpersonationBridge();
});

afterEach(() => {
  uninstallImpersonationBridge();
  vi.restoreAllMocks();
});

describe('http.ts X-Acting-Tenant header injection', () => {
  it('omits the header when no impersonation bridge is installed', async () => {
    installFetch(() => okJsonResponse());
    await request<unknown>(getToken, '/api/test');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers).not.toHaveProperty('X-Acting-Tenant');
    expect(headers.Authorization).toBe('Bearer test-token');
  });

  it('omits the header when bridge reports inactive (returns null)', async () => {
    installImpersonationBridge(
      () => null,
      () => Promise.resolve(true),
    );
    installFetch(() => okJsonResponse());
    await request<unknown>(getToken, '/api/test');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers).not.toHaveProperty('X-Acting-Tenant');
  });

  it('injects the header when bridge reports a tenant id', async () => {
    installImpersonationBridge(
      () => '22222222-2222-2222-2222-222222222222',
      () => Promise.resolve(true),
    );
    installFetch(() => okJsonResponse());
    await request<unknown>(getToken, '/api/test');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers['X-Acting-Tenant']).toBe('22222222-2222-2222-2222-222222222222');
  });
});

describe('http.ts first-write confirm gate', () => {
  it('does NOT call the gate for GET requests', async () => {
    const gate = vi.fn().mockResolvedValue(true);
    installImpersonationBridge(() => 't1', gate);
    installFetch(() => okJsonResponse());
    await request<unknown>(getToken, '/api/test', { method: 'GET' });
    expect(gate).not.toHaveBeenCalled();
  });

  it('calls the gate for POST and proceeds when confirmed', async () => {
    const gate = vi.fn().mockResolvedValue(true);
    installImpersonationBridge(() => 't1', gate);
    installFetch(() => okJsonResponse({ id: 'new' }));
    const result = await request<{ id: string }>(getToken, '/api/test', {
      method: 'POST',
      body: JSON.stringify({}),
    });
    expect(gate).toHaveBeenCalledTimes(1);
    expect(result).toEqual({ id: 'new' });
    // Header still injected on the actual fetch.
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers['X-Acting-Tenant']).toBe('t1');
  });

  it('throws a 412 ApiError when the gate resolves false (operator cancelled)', async () => {
    const gate = vi.fn().mockResolvedValue(false);
    installImpersonationBridge(() => 't1', gate);
    installFetch(() => okJsonResponse());
    await expect(
      request<unknown>(getToken, '/api/test', { method: 'PATCH' }),
    ).rejects.toMatchObject({ status: 412 });
    // Fetch must NOT have been called — the gate aborts before the wire.
    expect(calls).toHaveLength(0);
  });

  it('calls the gate for DELETE as well as POST/PATCH/PUT', async () => {
    const gate = vi.fn().mockResolvedValue(true);
    installImpersonationBridge(() => 't1', gate);
    installFetch(() => okJsonResponse());
    await request<unknown>(getToken, '/api/test', { method: 'DELETE', expect: 'void' });
    await request<unknown>(getToken, '/api/test', {
      method: 'PUT',
      body: JSON.stringify({}),
    });
    expect(gate).toHaveBeenCalledTimes(2);
  });
});
