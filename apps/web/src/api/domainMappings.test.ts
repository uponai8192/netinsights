import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  DomainMappingApiError,
  createMapping,
  deleteMapping,
  getMappingById,
  listMappings,
  updateMapping,
} from './domainMappings';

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

function fakeMapping(overrides: Record<string, unknown> = {}) {
  return {
    id: 'cred-1',
    source_domain: 'acme.example.com',
    destination_domain: 'acme.example.com',
    same_domain_name: true,
    postscript_strategy: 'keep',
    source_postscript: null,
    destination_postscript: null,
    notes: null,
    created_by_user_id: 'user-1',
    created_at: '2026-05-13T00:00:00Z',
    updated_at: '2026-05-13T00:00:00Z',
    ...overrides,
  };
}

beforeEach(() => {
  getToken.mockClear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('listMappings', () => {
  it('returns parsed array on 200', async () => {
    mockFetch({
      status: 200,
      json: () => Promise.resolve([fakeMapping()]),
    });
    const out = await listMappings(getToken);
    expect(out).toHaveLength(1);
    expect(out[0].source_domain).toBe('acme.example.com');
  });

  it('throws DomainMappingApiError with detail on 401', async () => {
    mockFetch({
      status: 401,
      text: () => Promise.resolve(JSON.stringify({ detail: 'unauthorized' })),
    });
    await expect(listMappings(getToken)).rejects.toMatchObject({
      name: 'DomainMappingApiError',
      status: 401,
      detail: 'unauthorized',
    });
  });

  it('throws with raw text on non-JSON 500', async () => {
    mockFetch({
      status: 500,
      text: () => Promise.resolve('plain server error'),
    });
    await expect(listMappings(getToken)).rejects.toMatchObject({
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
    await listMappings(getToken);
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
  });
});

describe('getMappingById', () => {
  it('URL-encodes the id', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve(fakeMapping({ id: 'a/b' })),
    } as Response);
    globalThis.fetch = fetchSpy;
    await getMappingById(getToken, 'a/b');
    expect(fetchSpy.mock.calls[0][0]).toBe('/api/mappings/a%2Fb');
  });

  it('throws on 404', async () => {
    mockFetch({
      status: 404,
      text: () => Promise.resolve(JSON.stringify({ detail: 'mapping not found' })),
    });
    await expect(getMappingById(getToken, 'missing')).rejects.toBeInstanceOf(DomainMappingApiError);
  });
});

describe('createMapping', () => {
  it('POSTs the body and returns parsed response', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 201,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve(fakeMapping()),
    } as Response);
    globalThis.fetch = fetchSpy;
    const out = await createMapping(getToken, {
      source_domain: 'acme.example.com',
      destination_domain: 'acme.example.com',
      same_domain_name: true,
      postscript_strategy: 'keep',
    });
    expect(out.source_domain).toBe('acme.example.com');
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string).same_domain_name).toBe(true);
  });

  it('surfaces 422 validation detail', async () => {
    mockFetch({
      status: 422,
      text: () => Promise.resolve(JSON.stringify({ detail: 'invalid' })),
    });
    await expect(
      createMapping(getToken, {
        source_domain: 'x',
        destination_domain: 'x',
        same_domain_name: true,
        postscript_strategy: 'keep',
      }),
    ).rejects.toMatchObject({ status: 422, detail: 'invalid' });
  });
});

describe('updateMapping', () => {
  it('PATCHes with body and returns parsed response', async () => {
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(''),
      json: () => Promise.resolve(fakeMapping({ notes: 'new' })),
    } as Response);
    globalThis.fetch = fetchSpy;
    const out = await updateMapping(getToken, 'cred-1', { notes: 'new' });
    expect(out.notes).toBe('new');
    const init = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe('PATCH');
  });
});

describe('deleteMapping', () => {
  it('resolves to undefined on 204', async () => {
    mockFetch({ status: 204, text: () => Promise.resolve('') });
    await expect(deleteMapping(getToken, 'cred-1')).resolves.toBeUndefined();
  });

  it('throws DomainMappingApiError on 404', async () => {
    mockFetch({
      status: 404,
      text: () => Promise.resolve(JSON.stringify({ detail: 'mapping not found' })),
    });
    await expect(deleteMapping(getToken, 'cred-1')).rejects.toBeInstanceOf(DomainMappingApiError);
  });
});
