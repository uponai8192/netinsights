import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MappingFormPage } from './MappingFormPage';

vi.mock('../auth/useAuth', () => ({
  useAuth: () => ({
    user: { email: 'tenant@example.com' },
    isAuthenticated: true,
    isLoading: false,
    roles: ['tenant_user'],
    tenantId: 'tenant-a',
    login: vi.fn(),
    logout: vi.fn(),
    getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
  }),
}));

function LocationProbe({
  onLocation,
}: {
  onLocation: (l: ReturnType<typeof useLocation>) => void;
}) {
  const loc = useLocation();
  onLocation(loc);
  return null;
}

function renderCreate(onLocation?: (l: ReturnType<typeof useLocation>) => void) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/mappings/new']}>
        <Routes>
          <Route path="/mappings/new" element={<MappingFormPage />} />
          <Route
            path="/mappings"
            element={<LocationProbe onLocation={onLocation ?? (() => undefined)} />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function renderEdit(id: string, onLocation?: (l: ReturnType<typeof useLocation>) => void) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/mappings/${id}/edit`]}>
        <Routes>
          <Route path="/mappings/:id/edit" element={<MappingFormPage />} />
          <Route
            path="/mappings"
            element={<LocationProbe onLocation={onLocation ?? (() => undefined)} />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: '',
    text: () => Promise.resolve(JSON.stringify(body)),
    json: () => Promise.resolve(body),
  } as Response;
}

function installFetch(handler: (init?: RequestInit) => Response | Promise<Response>) {
  globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => handler(init));
}

// Element accessors keyed by id (form labels share text with radio options).
const $ = <T extends HTMLElement>(id: string): T => {
  const el = document.getElementById(id);
  if (!el) throw new Error(`#${id} not in DOM`);
  return el as T;
};

const srcInput = () => $<HTMLInputElement>('source_domain');
const dstInput = () => $<HTMLInputElement>('destination_domain');
const srcPSInput = () => $<HTMLInputElement>('source_postscript');
const dstPSInput = () => $<HTMLInputElement>('destination_postscript');
const notesInput = () => $<HTMLTextAreaElement>('notes');

function mappingFixture(overrides: Record<string, unknown> = {}) {
  return {
    id: 'edit-1',
    source_domain: 'pre.example.com',
    destination_domain: 'pre.example.com',
    same_domain_name: true,
    postscript_strategy: 'keep',
    source_postscript: null,
    destination_postscript: null,
    notes: 'preloaded',
    created_by_user_id: 'user-1',
    created_at: '2026-05-13T00:00:00Z',
    updated_at: '2026-05-13T00:00:00Z',
    ...overrides,
  };
}

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('MappingFormPage — create mode', () => {
  it('renders blank form with defaults (same=true, strategy=keep)', () => {
    renderCreate();
    expect(srcInput().value).toBe('');
    expect(screen.getByText(/yes — same name/i)).toBeInTheDocument();
    expect(screen.getByText(/keep — postscript follows/i)).toBeInTheDocument();
    // destination_domain hidden when same=true
    expect(document.getElementById('destination_domain')).toBeNull();
  });

  it('toggling same_domain_name=false reveals destination_domain field', async () => {
    renderCreate();
    expect(document.getElementById('destination_domain')).toBeNull();
    await userEvent.click(screen.getByText(/no — different name/i));
    expect(document.getElementById('destination_domain')).not.toBeNull();
  });

  it('submit disabled when source_domain empty', () => {
    renderCreate();
    expect(screen.getByRole('button', { name: /save mapping/i })).toBeDisabled();
  });

  it('submit disabled when same=false and destination empty', async () => {
    renderCreate();
    await userEvent.type(srcInput(), 'src.example.com');
    await userEvent.click(screen.getByText(/no — different name/i));
    expect(screen.getByRole('button', { name: /save mapping/i })).toBeDisabled();
  });

  it('submit disabled when strategy=override and destination_postscript empty', async () => {
    renderCreate();
    await userEvent.type(srcInput(), 'src.example.com');
    await userEvent.click(screen.getByText(/override — replace postscript/i));
    expect(screen.getByRole('button', { name: /save mapping/i })).toBeDisabled();
    expect(
      screen.getByText(/Required when postscript strategy is "Override"/i),
    ).toBeInTheDocument();
  });

  it('amber warning for unusual domain chars', async () => {
    renderCreate();
    await userEvent.type(srcInput(), 'acme_under.example.com');
    expect(screen.getByText(/unusual characters/i)).toBeInTheDocument();
  });

  it('warning does not block submission', async () => {
    renderCreate();
    await userEvent.type(srcInput(), 'acme_under.example.com');
    expect(screen.getByRole('button', { name: /save mapping/i })).toBeEnabled();
  });

  it('submit posts correct body when same_domain_name=true (auto-fills destination)', async () => {
    let postBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'POST') {
        postBody = init.body as string;
        return jsonResponse(mappingFixture(), 201);
      }
      return jsonResponse({}, 404);
    });
    renderCreate();
    await userEvent.type(srcInput(), 'acme.example.com');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));
    await waitFor(() => expect(postBody).not.toBeNull());
    const parsed = JSON.parse(postBody!);
    expect(parsed.source_domain).toBe('acme.example.com');
    expect(parsed.destination_domain).toBe('acme.example.com');
    expect(parsed.same_domain_name).toBe(true);
    expect(parsed.postscript_strategy).toBe('keep');
  });

  it('submit success navigates to /mappings with create-success banner state', async () => {
    installFetch(() => jsonResponse(mappingFixture({ source_domain: 'new.example.com' }), 201));

    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderCreate((l) => {
      lastLocation = l;
    });
    await userEvent.type(srcInput(), 'new.example.com');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));
    await waitFor(() => expect(lastLocation?.pathname).toBe('/mappings'));
    const state = lastLocation!.state as {
      bannerState: { kind: string; sourceDomain: string };
    };
    expect(state.bannerState.kind).toBe('create-success');
    expect(state.bannerState.sourceDomain).toBe('new.example.com');
  });

  it('422 from API surfaces inline error message', async () => {
    installFetch((init) => {
      if (init?.method === 'POST') {
        return jsonResponse({ detail: 'already exists' }, 422);
      }
      return jsonResponse({}, 404);
    });
    renderCreate();
    await userEvent.type(srcInput(), 'dup.example.com');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));
    expect(await screen.findByText(/already exists/i)).toBeInTheDocument();
  });

  it('full create flow with override + destination_postscript', async () => {
    let postBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'POST') {
        postBody = init.body as string;
        return jsonResponse(mappingFixture(), 201);
      }
      return jsonResponse({}, 404);
    });
    renderCreate();
    await userEvent.type(srcInput(), 'src.example.com');
    await userEvent.click(screen.getByText(/no — different name/i));
    await userEvent.type(dstInput(), 'dst.example.com');
    await userEvent.click(screen.getByText(/override — replace postscript/i));
    await userEvent.type(srcPSInput(), '.mv');
    await userEvent.type(dstPSInput(), '.myvoip');
    await userEvent.type(notesInput(), 'rationale');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));
    await waitFor(() => expect(postBody).not.toBeNull());
    const parsed = JSON.parse(postBody!);
    expect(parsed).toMatchObject({
      source_domain: 'src.example.com',
      destination_domain: 'dst.example.com',
      same_domain_name: false,
      postscript_strategy: 'override',
      source_postscript: '.mv',
      destination_postscript: '.myvoip',
      notes: 'rationale',
    });
  });
});

describe('MappingFormPage — edit mode', () => {
  it('preloads form from getMappingById', async () => {
    installFetch(() =>
      jsonResponse(
        mappingFixture({
          source_domain: 'load.example.com',
          notes: 'preloaded',
        }),
      ),
    );
    renderEdit('edit-1');
    await waitFor(() => expect(srcInput().value).toBe('load.example.com'));
    expect(notesInput().value).toBe('preloaded');
  });

  it('submit sends PATCH with only edited fields', async () => {
    let patchBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'PATCH') {
        patchBody = init.body as string;
        return jsonResponse(mappingFixture({ notes: 'edited' }));
      }
      return jsonResponse(mappingFixture());
    });
    renderEdit('edit-1');
    await waitFor(() => expect(notesInput().value).toBe('preloaded'));

    await userEvent.clear(notesInput());
    await userEvent.type(notesInput(), 'edited');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));

    await waitFor(() => expect(patchBody).not.toBeNull());
    const parsed = JSON.parse(patchBody!);
    expect(parsed).toEqual({ notes: 'edited' });
    expect(parsed.source_domain).toBeUndefined();
  });

  it('submit success navigates with update-success banner state', async () => {
    installFetch((init) => {
      if (init?.method === 'PATCH') {
        return jsonResponse(mappingFixture({ source_domain: 'load.example.com', notes: 'edited' }));
      }
      return jsonResponse(mappingFixture({ source_domain: 'load.example.com' }));
    });

    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderEdit('edit-1', (l) => {
      lastLocation = l;
    });
    await waitFor(() => expect(notesInput().value).toBe('preloaded'));

    await userEvent.clear(notesInput());
    await userEvent.type(notesInput(), 'edited');
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));

    await waitFor(() => expect(lastLocation?.pathname).toBe('/mappings'));
    const state = lastLocation!.state as {
      bannerState: { kind: string; sourceDomain: string };
    };
    expect(state.bannerState.kind).toBe('update-success');
    expect(state.bannerState.sourceDomain).toBe('load.example.com');
  });

  it('empty notes textarea submits as null (clears the field)', async () => {
    let patchBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'PATCH') {
        patchBody = init.body as string;
        return jsonResponse(mappingFixture({ notes: null }));
      }
      return jsonResponse(mappingFixture());
    });
    renderEdit('edit-1');
    await waitFor(() => expect(notesInput().value).toBe('preloaded'));

    await userEvent.clear(notesInput());
    await userEvent.click(screen.getByRole('button', { name: /save mapping/i }));

    await waitFor(() => expect(patchBody).not.toBeNull());
    expect(JSON.parse(patchBody!)).toEqual({ notes: null });
  });
});
