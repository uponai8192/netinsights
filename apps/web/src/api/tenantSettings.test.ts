import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { TenantSettingsApiError, getTenantSettings, updateTenantSettings } from './tenantSettings';

const getToken = vi.fn().mockResolvedValue('test-token');

function mockFetch(response: Partial<Response>) {
  globalThis.fetch = vi.fn().mockResolvedValue({
    ok: response.status === undefined ? true : response.status < 400,
    status: response.status ?? 200,
    statusText: response.statusText ?? '',
    text: response.text ?? (() => Promise.resolve('')),
    json: response.json ?? (() => Promise.resolve({})),
  } as Response);
}

beforeEach(() => {
  getToken.mockClear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('getTenantSettings', () => {
  it('returns parsed object on 200', async () => {
    mockFetch({
      status: 200,
      json: () => Promise.resolve({ default_user_password: 'Welcome1' }),
    });
    const out = await getTenantSettings(getToken);
    expect(out).toEqual({ default_user_password: 'Welcome1' });
  });

  it('throws TenantSettingsApiError with detail on 401', async () => {
    mockFetch({
      status: 401,
      text: () => Promise.resolve(JSON.stringify({ detail: 'unauthorized' })),
    });
    await expect(getTenantSettings(getToken)).rejects.toMatchObject({
      name: 'TenantSettingsApiError',
      status: 401,
      detail: 'unauthorized',
    });
  });

  it('throws with raw text on non-JSON 500', async () => {
    mockFetch({
      status: 500,
      text: () => Promise.resolve('plain server error'),
    });
    await expect(getTenantSettings(getToken)).rejects.toMatchObject({
      status: 500,
      detail: 'plain server error',
    });
  });

  it('attaches Authorization: Bearer header', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve({ default_user_password: 'Welcome1' }),
    } as Response);
    globalThis.fetch = fetchSpy;
    await getTenantSettings(getToken);
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
  });
});

describe('updateTenantSettings', () => {
  it('PATCHes and returns parsed snapshot', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve({ default_user_password: 'NewPass' }),
    } as Response);
    globalThis.fetch = fetchSpy;
    const out = await updateTenantSettings(getToken, {
      default_user_password: 'NewPass',
    });
    expect(out).toEqual({ default_user_password: 'NewPass' });
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe('PATCH');
    expect(JSON.parse(init.body as string)).toEqual({
      default_user_password: 'NewPass',
    });
  });

  it('surfaces 422 detail', async () => {
    mockFetch({
      status: 422,
      text: () => Promise.resolve(JSON.stringify({ detail: 'cannot be null' })),
    });
    await expect(
      updateTenantSettings(getToken, { default_user_password: undefined }),
    ).rejects.toBeInstanceOf(TenantSettingsApiError);
  });

  it('attaches Authorization: Bearer header', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve({ default_user_password: 'x' }),
    } as Response);
    globalThis.fetch = fetchSpy;
    await updateTenantSettings(getToken, { default_user_password: 'x' });
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
  });
});
