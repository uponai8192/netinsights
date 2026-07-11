import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CredentialsPage } from './CredentialsPage';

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

function makeCredential(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    id: 'cred-1',
    label: 'Prod source',
    role: 'source',
    base_url: 'https://portal.example.com',
    auth_method: 'api_key',
    last_validated_at: '2026-05-13T12:00:00Z',
    last_validation_error: null,
    rate_limit_rps: null,
    rate_limit_burst: null,
    created_at: '2026-05-13T12:00:00Z',
    updated_at: '2026-05-13T12:00:00Z',
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/credentials']}>
        <Routes>
          <Route path="/credentials" element={<CredentialsPage />} />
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

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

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

describe('CredentialsPage', () => {
  it('renders loading skeleton initially', () => {
    installFetch(() => new Promise(() => undefined as never));
    renderPage();
    expect(screen.getByTestId('credentials-loading')).toBeInTheDocument();
  });

  it('empty state renders KeyRound icon + heading + CTA when list is empty', async () => {
    installFetch(() => jsonResponse([]));
    renderPage();
    expect(await screen.findByText(/no credentials yet/i)).toBeInTheDocument();
    expect(screen.getByTestId('empty-state-icon')).toBeInTheDocument();
    // Two "Add credentials" links exist: the top-of-page CTA and the
    // empty-state CTA (the spec says: keep both). Assert both are present.
    const ctas = screen.getAllByRole('link', { name: /add credentials/i });
    expect(ctas).toHaveLength(2);
  });

  it('renders empty state when API returns []', async () => {
    installFetch(() => jsonResponse([]));
    renderPage();
    expect(await screen.findByText(/no credentials yet/i)).toBeInTheDocument();
  });

  it('renders multiple credentials', async () => {
    installFetch(() =>
      jsonResponse([
        makeCredential({ id: 'a', label: 'A' }),
        makeCredential({ id: 'b', label: 'B', role: 'destination' }),
      ]),
    );
    renderPage();
    expect(await screen.findByText('A')).toBeInTheDocument();
    expect(screen.getByText('B')).toBeInTheDocument();
  });

  it('shows green dot for validated credential', async () => {
    installFetch(() =>
      jsonResponse([
        makeCredential({
          last_validated_at: new Date(Date.now() - 60_000).toISOString(),
          last_validation_error: null,
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/validated/i)).toBeInTheDocument();
  });

  it('shows red dot with error for failed credential', async () => {
    installFetch(() =>
      jsonResponse([
        makeCredential({
          last_validated_at: null,
          last_validation_error: '401 Unauthorized — check credentials',
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/Failed: 401 Unauthorized/i)).toBeInTheDocument();
  });

  it('shows gray dot for never-validated credential', async () => {
    installFetch(() =>
      jsonResponse([
        makeCredential({
          last_validated_at: null,
          last_validation_error: null,
        }),
      ]),
    );
    renderPage();
    expect(await screen.findByText(/never validated/i)).toBeInTheDocument();
  });

  it('re-probe triggers API call and updates row state on success', async () => {
    let callCount = 0;
    installFetch((call) => {
      callCount++;
      if (call.url.endsWith('/probe')) {
        return jsonResponse({
          status: 'ok',
          error: null,
          latency_ms: 42,
          http_status: 200,
          checked_at: new Date().toISOString(),
        });
      }
      return jsonResponse([
        makeCredential({
          last_validated_at: null,
          last_validation_error: 'old error',
        }),
      ]);
    });

    renderPage();
    await screen.findByText(/failed: old error/i);

    await userEvent.click(screen.getByRole('button', { name: /re-probe/i }));
    expect(await screen.findByText(/probe succeeded/i)).toBeInTheDocument();
    expect(callCount).toBeGreaterThanOrEqual(2);
  });

  it('re-probe failure shows error message', async () => {
    installFetch((call) => {
      if (call.url.endsWith('/probe')) {
        return jsonResponse(
          {
            status: 'failed',
            error: 'still broken',
            latency_ms: 5,
            http_status: 502,
            checked_at: new Date().toISOString(),
          },
          200,
        );
      }
      return jsonResponse([makeCredential()]);
    });
    renderPage();
    await screen.findByText('Prod source');
    await userEvent.click(screen.getByRole('button', { name: /re-probe/i }));
    expect(await screen.findByText(/probe failed: still broken/i)).toBeInTheDocument();
  });

  it('delete opens confirmation modal with credential label', async () => {
    installFetch(() => jsonResponse([makeCredential()]));
    renderPage();
    await screen.findByText('Prod source');
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    const dialog = screen.getByRole('alertdialog');
    expect(
      within(dialog).getByRole('heading', { name: /delete credentials/i }),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('Prod source')).toBeInTheDocument();
  });

  it('modal Cancel closes without API call', async () => {
    const fetchSpy = vi.fn(async () => jsonResponse([makeCredential()]));
    globalThis.fetch = fetchSpy;
    renderPage();
    await screen.findByText('Prod source');
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    const initialCalls = fetchSpy.mock.calls.length;
    await userEvent.click(screen.getByRole('button', { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(fetchSpy.mock.calls.length).toBe(initialCalls);
  });

  it('modal Delete calls API, removes row, shows success banner', async () => {
    let deleted = false;
    installFetch((call) => {
      if (call.init?.method === 'DELETE') {
        deleted = true;
        return emptyResponse(204);
      }
      return jsonResponse(deleted ? [] : [makeCredential()]);
    });
    renderPage();
    await screen.findByText('Prod source');
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await userEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    );
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(screen.queryByText('Prod source')).not.toBeInTheDocument();
    expect(screen.getByText(/credentials 'Prod source' deleted/i)).toBeInTheDocument();
  });

  it('failed delete restores row and shows error banner', async () => {
    installFetch((call) => {
      if (call.init?.method === 'DELETE') {
        return jsonResponse({ detail: 'server down' }, 500);
      }
      return jsonResponse([makeCredential()]);
    });
    renderPage();
    await screen.findByText('Prod source');
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await userEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    );
    expect(await screen.findByText(/delete failed/i)).toBeInTheDocument();
    expect(screen.getByText('Prod source')).toBeInTheDocument();
  });
});
