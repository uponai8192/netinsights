import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AddCredentialsPage } from './AddCredentialsPage';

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

function renderPage(onLocation?: (l: ReturnType<typeof useLocation>) => void) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/credentials/new']}>
        <Routes>
          <Route path="/credentials/new" element={<AddCredentialsPage />} />
          <Route
            path="/credentials"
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

// Disambiguation helpers. The visible form labels duplicate the radio option
// labels (e.g. "API key" appears both on the auth-method radio and on the
// input field). Querying by element id avoids the ambiguity.
const $ = <T extends HTMLElement>(id: string): T => {
  const el = document.getElementById(id);
  if (!el) throw new Error(`#${id} not in DOM`);
  return el as T;
};

const labelInput = () => $<HTMLInputElement>('label');
const baseUrlInput = () => $<HTMLInputElement>('base_url');
const apiKeyInput = () => $<HTMLInputElement>('api_key');
const clientIdInput = () => $<HTMLInputElement>('client_id');
const clientSecretInput = () => $<HTMLInputElement>('client_secret');
const usernameInput = () => $<HTMLInputElement>('username');
const passwordInput = () => $<HTMLInputElement>('password');

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('AddCredentialsPage', () => {
  it('renders all initial fields with api_key as default', () => {
    renderPage();
    expect(labelInput()).toBeInTheDocument();
    expect(baseUrlInput()).toBeInTheDocument();
    expect(apiKeyInput()).toBeInTheDocument();
    expect(document.getElementById('client_id')).toBeNull();
  });

  it('switching to oauth2 shows four fields, hides api_key', async () => {
    renderPage();
    await userEvent.click(screen.getByText(/oauth2 password grant/i));
    expect(document.getElementById('client_id')).not.toBeNull();
    expect(document.getElementById('client_secret')).not.toBeNull();
    expect(document.getElementById('username')).not.toBeNull();
    expect(document.getElementById('password')).not.toBeNull();
    expect(document.getElementById('api_key')).toBeNull();
  });

  it('switching auth method preserves typed values', async () => {
    renderPage();
    await userEvent.type(apiKeyInput(), 'k1');
    await userEvent.click(screen.getByText(/oauth2 password grant/i));
    await userEvent.click(screen.getByText(/^api key$/i));
    expect(apiKeyInput().value).toBe('k1');
  });

  it('submit disabled when label empty', () => {
    renderPage();
    expect(screen.getByRole('button', { name: /save credentials/i })).toBeDisabled();
  });

  it('submit disabled when base_url not https', async () => {
    renderPage();
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'http://no');
    await userEvent.type(apiKeyInput(), 'k');
    expect(screen.getByRole('button', { name: /save credentials/i })).toBeDisabled();
    expect(screen.getByText(/must start with https/i)).toBeInTheDocument();
  });

  it('show/hide toggle reveals masked input', async () => {
    renderPage();
    const apiInput = apiKeyInput();
    expect(apiInput.type).toBe('password');
    await userEvent.click(screen.getByRole('button', { name: /show/i }));
    expect(apiInput.type).toBe('text');
  });

  it('submit assembles api_key JSON', async () => {
    let postBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'POST') {
        postBody = init.body as string;
        return jsonResponse(
          {
            credential: {
              id: 'a',
              label: 'L',
              role: 'source',
              base_url: 'https://x',
              auth_method: 'api_key',
              last_validated_at: '2026-05-13T00:00:00Z',
              last_validation_error: null,
              rate_limit_rps: null,
              rate_limit_burst: null,
              created_at: '2026-05-13T00:00:00Z',
              updated_at: '2026-05-13T00:00:00Z',
            },
            probe: {
              status: 'ok',
              error: null,
              latency_ms: 10,
              http_status: 200,
              checked_at: '2026-05-13T00:00:00Z',
            },
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    renderPage();
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.type(apiKeyInput(), 'k123');
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));

    await waitFor(() => expect(postBody).not.toBeNull());
    const parsed = JSON.parse(postBody!);
    expect(parsed.secret_payload).toBe('{"api_key":"k123"}');
    expect(parsed.auth_method).toBe('api_key');
  });

  it('submit assembles oauth2 JSON', async () => {
    let postBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'POST') {
        postBody = init.body as string;
        return jsonResponse(
          {
            credential: {
              id: 'a',
              label: 'L',
              role: 'source',
              base_url: 'https://x',
              auth_method: 'oauth2_password_grant',
              last_validated_at: '2026-05-13T00:00:00Z',
              last_validation_error: null,
              rate_limit_rps: null,
              rate_limit_burst: null,
              created_at: '2026-05-13T00:00:00Z',
              updated_at: '2026-05-13T00:00:00Z',
            },
            probe: {
              status: 'ok',
              error: null,
              latency_ms: 10,
              http_status: 200,
              checked_at: '2026-05-13T00:00:00Z',
            },
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    renderPage();
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.click(screen.getByText(/oauth2 password grant/i));
    await userEvent.type(clientIdInput(), 'cid');
    await userEvent.type(clientSecretInput(), 'csec');
    await userEvent.type(usernameInput(), 'u');
    await userEvent.type(passwordInput(), 'p');
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));

    await waitFor(() => expect(postBody).not.toBeNull());
    const parsed = JSON.parse(postBody!);
    expect(JSON.parse(parsed.secret_payload)).toEqual({
      client_id: 'cid',
      client_secret: 'csec',
      username: 'u',
      password: 'p',
    });
  });

  it('navigates to /credentials with create-success banner state on probe ok', async () => {
    installFetch(() =>
      jsonResponse(
        {
          credential: {
            id: 'a',
            label: 'L',
            role: 'source',
            base_url: 'https://x',
            auth_method: 'api_key',
            last_validated_at: '2026-05-13T00:00:00Z',
            last_validation_error: null,
            rate_limit_rps: null,
            rate_limit_burst: null,
            created_at: '2026-05-13T00:00:00Z',
            updated_at: '2026-05-13T00:00:00Z',
          },
          probe: {
            status: 'ok',
            error: null,
            latency_ms: 10,
            http_status: 200,
            checked_at: '2026-05-13T00:00:00Z',
          },
        },
        201,
      ),
    );

    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderPage((l) => {
      lastLocation = l;
    });
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.type(apiKeyInput(), 'k');
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));

    await waitFor(() => expect(lastLocation?.pathname).toBe('/credentials'));
    const state = lastLocation!.state as { bannerState: { kind: string; label: string } };
    expect(state.bannerState.kind).toBe('create-success');
    expect(state.bannerState.label).toBe('L');
  });

  it('navigates with create-warning when probe failed', async () => {
    installFetch(() =>
      jsonResponse(
        {
          credential: {
            id: 'a',
            label: 'L',
            role: 'source',
            base_url: 'https://x',
            auth_method: 'api_key',
            last_validated_at: null,
            last_validation_error: '401 Unauthorized',
            rate_limit_rps: null,
            rate_limit_burst: null,
            created_at: '2026-05-13T00:00:00Z',
            updated_at: '2026-05-13T00:00:00Z',
          },
          probe: {
            status: 'failed',
            error: '401 Unauthorized',
            latency_ms: 10,
            http_status: 401,
            checked_at: '2026-05-13T00:00:00Z',
          },
        },
        201,
      ),
    );

    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderPage((l) => {
      lastLocation = l;
    });
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.type(apiKeyInput(), 'k');
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));

    await waitFor(() => expect(lastLocation?.pathname).toBe('/credentials'));
    const state = lastLocation!.state as {
      bannerState: { kind: string; label: string; error: string };
    };
    expect(state.bannerState.kind).toBe('create-warning');
    expect(state.bannerState.error).toBe('401 Unauthorized');
  });

  it('shows error and stays on form on 422', async () => {
    installFetch(() => jsonResponse({ detail: 'bad shape' }, 422));
    renderPage();
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.type(apiKeyInput(), 'k');
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));
    expect(await screen.findByText(/bad shape/i)).toBeInTheDocument();
    expect(labelInput()).toBeInTheDocument();
  });

  // ----- plaintext-leak DOM canary -----
  it('no plaintext secret persists in the DOM after submit', async () => {
    const NEEDLE = 'S3CRET-needle-do-not-leak';
    installFetch(() =>
      jsonResponse(
        {
          credential: {
            id: 'a',
            label: 'L',
            role: 'source',
            base_url: 'https://x',
            auth_method: 'api_key',
            last_validated_at: '2026-05-13T00:00:00Z',
            last_validation_error: null,
            rate_limit_rps: null,
            rate_limit_burst: null,
            created_at: '2026-05-13T00:00:00Z',
            updated_at: '2026-05-13T00:00:00Z',
          },
          probe: {
            status: 'ok',
            error: null,
            latency_ms: 10,
            http_status: 200,
            checked_at: '2026-05-13T00:00:00Z',
          },
        },
        201,
      ),
    );

    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderPage((l) => {
      lastLocation = l;
    });
    await userEvent.type(labelInput(), 'L');
    await userEvent.type(baseUrlInput(), 'https://x');
    await userEvent.type(apiKeyInput(), NEEDLE);
    await userEvent.click(screen.getByRole('button', { name: /save credentials/i }));

    await waitFor(() => expect(lastLocation?.pathname).toBe('/credentials'));
    expect(document.body.innerHTML).not.toContain(NEEDLE);
  });
});
