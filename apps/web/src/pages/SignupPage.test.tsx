import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SignupPage } from './SignupPage';

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: '',
    text: () => Promise.resolve(JSON.stringify(body)),
    json: () => Promise.resolve(body),
  } as Response;
}

function textResponse(body: string, status: number): Response {
  return {
    ok: status < 400,
    status,
    statusText: '',
    text: () => Promise.resolve(body),
    json: () => Promise.reject(new Error('not json')),
  } as Response;
}

function installFetch(handler: (url: string, init?: RequestInit) => Response | Promise<Response>) {
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) =>
    handler(String(url), init),
  ) as unknown as typeof fetch;
}

function LocationProbe({
  onLocation,
}: {
  onLocation: (l: ReturnType<typeof useLocation>) => void;
}) {
  const loc = useLocation();
  onLocation(loc);
  return null;
}

function renderPage(opts: {
  token?: string | null;
  onLocation?: (l: ReturnType<typeof useLocation>) => void;
}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const entry = opts.token === null ? '/signup' : `/signup?token=${opts.token ?? 'tok-123'}`;
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/signup" element={<SignupPage />} />
          <Route
            path="/"
            element={<LocationProbe onLocation={opts.onLocation ?? (() => undefined)} />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const validInvitation = {
  email: 'jane@example.com',
  tenant_name: 'Acme Corp',
  expires_at: '2026-06-01T12:00:00Z',
};

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('SignupPage', () => {
  it('renders InvalidInvitationView when no token is in the URL', async () => {
    installFetch(() => jsonResponse(validInvitation));
    renderPage({ token: null });
    expect(await screen.findByText(/invitation not available/i)).toBeInTheDocument();
    expect(screen.getByText(/no invitation token/i)).toBeInTheDocument();
  });

  it('renders 404 invalid-invitation message when API returns 404', async () => {
    installFetch(() => textResponse(JSON.stringify({ detail: 'not found' }), 404));
    renderPage({});
    expect(await screen.findByText(/invitation not available/i)).toBeInTheDocument();
    expect(screen.getByText(/invalid, has been used, or has expired/i)).toBeInTheDocument();
  });

  it('renders skeleton during invitation fetch', () => {
    installFetch(() => new Promise(() => undefined as never));
    renderPage({});
    expect(screen.getByTestId('signup-loading')).toBeInTheDocument();
  });

  it('renders branded onboarding form when invitation loads successfully', async () => {
    installFetch(() => jsonResponse(validInvitation));
    renderPage({});
    expect(await screen.findByText(/welcome to uponai/i)).toBeInTheDocument();
    // Pre-filled email
    const emailInput = document.getElementById('email') as HTMLInputElement;
    expect(emailInput.value).toBe('jane@example.com');
    // Submit button uses audience-reframe label
    expect(screen.getByRole('button', { name: /create my workspace/i })).toBeInTheDocument();
    // tenant_name appears in the welcome line
    expect(screen.getByText(/Acme Corp/)).toBeInTheDocument();
  });

  it('500 from submit renders humanized FormError, not raw status string', async () => {
    let posted = false;
    installFetch((_url, init) => {
      if (init?.method === 'POST') {
        posted = true;
        return textResponse(JSON.stringify({ detail: 'server error' }), 500);
      }
      return jsonResponse(validInvitation);
    });
    renderPage({});
    await screen.findByText(/welcome to uponai/i);

    await userEvent.type(document.getElementById('name') as HTMLInputElement, 'Jane');
    await userEvent.type(document.getElementById('password') as HTMLInputElement, 'PasswordX1');
    await userEvent.click(screen.getByRole('button', { name: /create my workspace/i }));

    await waitFor(() => expect(posted).toBe(true));
    // humanizeError 500 → "something went wrong on our side"
    expect(await screen.findByText(/something went wrong on our side/i)).toBeInTheDocument();
    // No raw "500: server error" leak
    expect(screen.queryByText(/^500:/)).not.toBeInTheDocument();
  });

  it('422 short detail passes through verbatim (humanizeError passthrough)', async () => {
    installFetch((_url, init) => {
      if (init?.method === 'POST') {
        return textResponse(JSON.stringify({ detail: 'Name already taken' }), 422);
      }
      return jsonResponse(validInvitation);
    });
    renderPage({});
    await screen.findByText(/welcome to uponai/i);

    await userEvent.type(document.getElementById('name') as HTMLInputElement, 'Jane');
    await userEvent.type(document.getElementById('password') as HTMLInputElement, 'PasswordX1');
    await userEvent.click(screen.getByRole('button', { name: /create my workspace/i }));

    expect(await screen.findByText('Name already taken')).toBeInTheDocument();
  });

  it('successful submit navigates to /?signup=success', async () => {
    installFetch((_url, init) => {
      if (init?.method === 'POST') {
        return jsonResponse({ tenant_id: 't1', user_id: 'u1', message: 'ok' });
      }
      return jsonResponse(validInvitation);
    });
    let lastLocation: ReturnType<typeof useLocation> | null = null;
    renderPage({
      onLocation: (l) => {
        lastLocation = l;
      },
    });
    await screen.findByText(/welcome to uponai/i);

    await userEvent.type(document.getElementById('name') as HTMLInputElement, 'Jane');
    await userEvent.type(document.getElementById('password') as HTMLInputElement, 'PasswordX1');
    await userEvent.click(screen.getByRole('button', { name: /create my workspace/i }));

    await waitFor(() =>
      expect((lastLocation as ReturnType<typeof useLocation> | null)?.pathname).toBe('/'),
    );
    expect((lastLocation as ReturnType<typeof useLocation> | null)?.search).toBe('?signup=success');
  });
});
