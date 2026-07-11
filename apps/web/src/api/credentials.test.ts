import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CredentialApiError,
  createCredential,
  deleteCredential,
  getCredentialById,
  listCredentials,
  probeCredential,
} from './credentials';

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

describe('listCredentials', () => {
  it('returns parsed array on 200', async () => {
    mockFetch({
      status: 200,
      json: () =>
        Promise.resolve([
          {
            id: 'a',
            label: 'L',
            role: 'source',
            base_url: 'https://x',
            auth_method: 'api_key',
            last_validated_at: null,
            last_validation_error: null,
            rate_limit_rps: null,
            rate_limit_burst: null,
            created_at: '2026-05-13T00:00:00Z',
            updated_at: '2026-05-13T00:00:00Z',
          },
        ]),
    });
    const out = await listCredentials(getToken);
    expect(out).toHaveLength(1);
    expect(out[0].id).toBe('a');
  });

  it('throws CredentialApiError with detail on 4xx JSON body', async () => {
    mockFetch({
      status: 401,
      text: () => Promise.resolve(JSON.stringify({ detail: 'bad token' })),
    });
    await expect(listCredentials(getToken)).rejects.toMatchObject({
      name: 'CredentialApiError',
      status: 401,
      detail: 'bad token',
    });
  });

  it('throws CredentialApiError with raw text on 4xx non-JSON body', async () => {
    mockFetch({
      status: 500,
      text: () => Promise.resolve('plain server error'),
    });
    await expect(listCredentials(getToken)).rejects.toMatchObject({
      status: 500,
      detail: 'plain server error',
    });
  });

  it('attaches Authorization: Bearer header', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve('[]'),
      json: () => Promise.resolve([]),
    } as Response);
    globalThis.fetch = fetchSpy;
    await listCredentials(getToken);
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
  });
});

describe('createCredential', () => {
  it('POSTs the body and parses CredentialCreateResponse', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 201,
      text: () => Promise.resolve(''),
      json: () =>
        Promise.resolve({
          credential: {
            id: 'a',
            label: 'L',
            role: 'source',
            base_url: 'https://x',
            auth_method: 'api_key',
            last_validated_at: null,
            last_validation_error: null,
            rate_limit_rps: null,
            rate_limit_burst: null,
            created_at: '2026-05-13T00:00:00Z',
            updated_at: '2026-05-13T00:00:00Z',
          },
          probe: {
            status: 'ok',
            error: null,
            latency_ms: 12,
            http_status: 200,
            checked_at: '2026-05-13T00:00:00Z',
          },
        }),
    } as Response);
    globalThis.fetch = fetchSpy;
    const out = await createCredential(getToken, {
      label: 'L',
      role: 'source',
      base_url: 'https://x',
      auth_method: 'api_key',
      secret_payload: '{"api_key":"k"}',
    });
    expect(out.probe.status).toBe('ok');
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string).label).toBe('L');
  });

  it('surfaces 422 validation detail', async () => {
    mockFetch({
      status: 422,
      text: () => Promise.resolve(JSON.stringify({ detail: 'invalid base_url' })),
    });
    await expect(
      createCredential(getToken, {
        label: 'L',
        role: 'source',
        base_url: 'http://no',
        auth_method: 'api_key',
        secret_payload: '{}',
      }),
    ).rejects.toMatchObject({ status: 422, detail: 'invalid base_url' });
  });
});

describe('deleteCredential', () => {
  it('resolves to undefined on 204', async () => {
    mockFetch({ status: 204, text: () => Promise.resolve('') });
    await expect(deleteCredential(getToken, 'abc')).resolves.toBeUndefined();
  });

  it('throws CredentialApiError on 404', async () => {
    mockFetch({
      status: 404,
      text: () => Promise.resolve(JSON.stringify({ detail: 'credential not found' })),
    });
    await expect(deleteCredential(getToken, 'abc')).rejects.toBeInstanceOf(CredentialApiError);
  });
});

describe('probeCredential', () => {
  it('returns parsed ProbeResult on 200', async () => {
    mockFetch({
      status: 200,
      text: () => Promise.resolve(''),
      json: () =>
        Promise.resolve({
          status: 'failed',
          error: '401 Unauthorized — check credentials',
          latency_ms: 17,
          http_status: 401,
          checked_at: '2026-05-13T00:00:00Z',
        }),
    });
    const out = await probeCredential(getToken, 'abc');
    expect(out.status).toBe('failed');
    expect(out.http_status).toBe(401);
  });
});

describe('getCredentialById', () => {
  it('URL-encodes the id', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () =>
        Promise.resolve({
          id: 'a/b',
          label: 'L',
          role: 'source',
          base_url: 'https://x',
          auth_method: 'api_key',
          last_validated_at: null,
          last_validation_error: null,
          rate_limit_rps: null,
          rate_limit_burst: null,
          created_at: '2026-05-13T00:00:00Z',
          updated_at: '2026-05-13T00:00:00Z',
        }),
    } as Response);
    globalThis.fetch = fetchSpy;
    await getCredentialById(getToken, 'a/b');
    expect(fetchSpy.mock.calls[0][0]).toBe('/api/credentials/a%2Fb');
  });
});
