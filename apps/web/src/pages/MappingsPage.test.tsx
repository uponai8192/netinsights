import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MappingsPage } from './MappingsPage';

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

function makeMapping(overrides: Record<string, unknown> = {}) {
  return {
    id: 'm-1',
    source_domain: 'acme.example.com',
    destination_domain: 'acme.example.com',
    same_domain_name: true,
    postscript_strategy: 'keep',
    source_postscript: null,
    destination_postscript: null,
    notes: null,
    created_by_user_id: 'user-1',
    created_at: '2026-05-13T12:00:00Z',
    updated_at: '2026-05-13T12:00:00Z',
    last_migrated_at: null,
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/mappings']}>
        <Routes>
          <Route path="/mappings" element={<MappingsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function installFetch(handler: (call: FetchCall) => Response | Promise<Response>) {
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    return handler({ url: String(url), init });
  });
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

function emptyResponse(status = 204): Response {
  return {
    ok: status < 400,
    status,
    statusText: '',
    text: () => Promise.resolve(''),
    json: () => Promise.resolve(null),
  } as Response;
}

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('MappingsPage', () => {
  it('renders loading skeleton initially', () => {
    installFetch(() => new Promise(() => undefined as never));
    renderPage();
    expect(screen.getByTestId('mappings-loading')).toBeInTheDocument();
  });

  it('empty state renders ArrowLeftRight icon + heading + CTA when list is empty', async () => {
    installFetch(() => jsonResponse([]));
    renderPage();
    expect(await screen.findByText(/no mappings yet/i)).toBeInTheDocument();
    expect(screen.getByTestId('empty-state-icon')).toBeInTheDocument();
    // Two "Add a new mapping" links exist: top-of-page CTA + empty-state CTA.
    const ctas = screen.getAllByRole('link', { name: /add a new mapping/i });
    expect(ctas).toHaveLength(2);
  });

  it('mode badge uses mode-postscript variant when postscript_strategy is override', async () => {
    installFetch(() =>
      jsonResponse([
        makeMapping({
          same_domain_name: true,
          postscript_strategy: 'override',
          source_postscript: '.mv',
          destination_postscript: '.myvoip',
        }),
      ]),
    );
    renderPage();
    // The mode label text is wrapped in a Badge with the mode-postscript
    // variant — query by class fragment characteristic to that variant.
    const label = await screen.findByText(/same domain.*\.mv.*\.myvoip/i);
    expect(label.className).toMatch(/bg-amber-500\/10|text-amber-300/);
  });

  it('renders empty state when API returns []', async () => {
    installFetch(() => jsonResponse([]));
    renderPage();
    expect(await screen.findByText(/no mappings yet/i)).toBeInTheDocument();
  });

  it('renders mappings sorted by source_domain (server-provided order preserved)', async () => {
    installFetch(() =>
      jsonResponse([
        makeMapping({
          id: 'a',
          source_domain: 'a.example.com',
          destination_domain: 'a.example.com',
        }),
        makeMapping({
          id: 'b',
          source_domain: 'b.example.com',
          destination_domain: 'b.example.com',
        }),
        makeMapping({
          id: 'c',
          source_domain: 'c.example.com',
          destination_domain: 'c.example.com',
        }),
      ]),
    );
    renderPage();
    const headings = await screen.findAllByRole('heading', { level: 3 });
    expect(headings.map((h) => h.textContent)).toEqual([
      'a.example.com → a.example.com',
      'b.example.com → b.example.com',
      'c.example.com → c.example.com',
    ]);
  });

  it('mode label is "Pure passthrough" for same+keep', async () => {
    installFetch(() => jsonResponse([makeMapping()]));
    renderPage();
    expect(await screen.findByText(/pure passthrough/i)).toBeInTheDocument();
  });

  it('mode label includes postscripts for same+override', async () => {
    installFetch(() =>
      jsonResponse([
        makeMapping({
          same_domain_name: true,
          postscript_strategy: 'override',
          source_postscript: '.mv',
          destination_postscript: '.myvoip',
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/same domain.*\.mv.*\.myvoip/i)).toBeInTheDocument();
  });

  it('mode label is "Domain rewrite, postscript follows" for diff+keep', async () => {
    installFetch(() =>
      jsonResponse([
        makeMapping({
          same_domain_name: false,
          destination_domain: 'other.example.com',
          postscript_strategy: 'keep',
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/domain rewrite, postscript follows/i)).toBeInTheDocument();
  });

  it('mode label is "Domain + postscript rewrite" for diff+override', async () => {
    installFetch(() =>
      jsonResponse([
        makeMapping({
          same_domain_name: false,
          destination_domain: 'other.example.com',
          postscript_strategy: 'override',
          source_postscript: '.mv',
          destination_postscript: '.myvoip',
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/domain \+ postscript rewrite/i)).toBeInTheDocument();
  });

  it('renders notes when non-null', async () => {
    installFetch(() => jsonResponse([makeMapping({ notes: 'A note about this mapping' })]));
    renderPage();
    expect(await screen.findByText('A note about this mapping')).toBeInTheDocument();
  });

  it('does not render notes element when null', async () => {
    installFetch(() => jsonResponse([makeMapping({ notes: null })]));
    renderPage();
    await screen.findByText(/pure passthrough/i);
    // No italic notes element visible.
    expect(document.querySelector('p.italic')).toBeNull();
  });

  it('Edit link points to /mappings/{id}/edit', async () => {
    installFetch(() => jsonResponse([makeMapping({ id: 'abc' })]));
    renderPage();
    const editLink = await screen.findByRole('link', { name: /^edit$/i });
    expect(editLink.getAttribute('href')).toBe('/mappings/abc/edit');
  });

  it('Delete opens confirmation modal with source domain', async () => {
    installFetch(() => jsonResponse([makeMapping()]));
    renderPage();
    await screen.findByText(/pure passthrough/i);
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    const dialog = screen.getByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: /delete mapping/i })).toBeInTheDocument();
    expect(within(dialog).getByText('acme.example.com')).toBeInTheDocument();
  });

  it('Modal Cancel closes without API call', async () => {
    const fetchSpy = vi.fn(async () => jsonResponse([makeMapping()]));
    globalThis.fetch = fetchSpy;
    renderPage();
    await screen.findByText(/pure passthrough/i);
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    const initial = fetchSpy.mock.calls.length;
    await userEvent.click(screen.getByRole('button', { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(fetchSpy.mock.calls.length).toBe(initial);
  });

  it('Modal Delete calls API, removes row, shows success banner', async () => {
    let deleted = false;
    installFetch((call) => {
      if (call.init?.method === 'DELETE') {
        deleted = true;
        return emptyResponse(204);
      }
      return jsonResponse(deleted ? [] : [makeMapping()]);
    });
    renderPage();
    await screen.findByText(/pure passthrough/i);
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await userEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    );
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(screen.getByText(/mapping for 'acme\.example\.com' deleted/i)).toBeInTheDocument();
  });

  it('Failed delete restores row and shows error banner', async () => {
    installFetch((call) => {
      if (call.init?.method === 'DELETE') {
        return jsonResponse({ detail: 'server down' }, 500);
      }
      return jsonResponse([makeMapping()]);
    });
    renderPage();
    await screen.findByText(/pure passthrough/i);
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await userEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    );
    expect(await screen.findByText(/delete failed/i)).toBeInTheDocument();
    expect(screen.getByText(/pure passthrough/i)).toBeInTheDocument();
  });
});
