import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { InvitePage } from './InvitePage';

vi.mock('../auth/useAuth', () => ({
  useAuth: () => ({
    user: { email: 'admin@example.com' },
    isAuthenticated: true,
    isLoading: false,
    roles: ['uponai_admin'],
    tenantId: null,
    login: vi.fn(),
    logout: vi.fn(),
    getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
  }),
}));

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

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/admin/invite']}>
        <Routes>
          <Route path="/admin/invite" element={<InvitePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const successResponse = {
  id: 'inv-1',
  email: 'jane@acmecorp.com',
  tenant_name: 'Acme Corp',
  status: 'pending',
  expires_at: '2026-06-01T12:00:00Z',
  accepted_at: null,
  created_at: '2026-05-14T12:00:00Z',
  inviter_user_id: 'admin-1',
  token: 'tok-abc',
  signup_url: 'https://app.example.com/signup?token=tok-abc',
};

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('InvitePage', () => {
  it('renders form with email + workspace name fields and audience-reframe labels', () => {
    installFetch(() => jsonResponse({}));
    renderPage();
    expect(screen.getByText(/invite a client/i)).toBeInTheDocument();
    expect(screen.getByText(/workspace name/i)).toBeInTheDocument();
    expect(document.getElementById('email')).not.toBeNull();
    expect(document.getElementById('tenant')).not.toBeNull();
    expect(screen.getByRole('button', { name: /send invitation/i })).toBeInTheDocument();
  });

  it('submit assembles tenant_name in request body', async () => {
    let postBody: string | null = null;
    installFetch((init) => {
      if (init?.method === 'POST') {
        postBody = init.body as string;
        return jsonResponse(successResponse);
      }
      return jsonResponse({}, 404);
    });
    renderPage();
    await userEvent.type(document.getElementById('email') as HTMLInputElement, 'jane@acmecorp.com');
    await userEvent.type(document.getElementById('tenant') as HTMLInputElement, 'Acme Corp');
    await userEvent.click(screen.getByRole('button', { name: /send invitation/i }));

    await waitFor(() => expect(postBody).not.toBeNull());
    expect(JSON.parse(postBody!)).toEqual({
      email: 'jane@acmecorp.com',
      tenant_name: 'Acme Corp',
    });
  });

  it('successful POST renders InviteSuccess with email + signup_url widget', async () => {
    installFetch((init) => {
      if (init?.method === 'POST') return jsonResponse(successResponse);
      return jsonResponse({}, 404);
    });
    renderPage();
    await userEvent.type(document.getElementById('email') as HTMLInputElement, 'jane@acmecorp.com');
    await userEvent.type(document.getElementById('tenant') as HTMLInputElement, 'Acme Corp');
    await userEvent.click(screen.getByRole('button', { name: /send invitation/i }));

    expect(await screen.findByRole('heading', { name: /invitation created/i })).toBeInTheDocument();
    expect(screen.getByText('jane@acmecorp.com')).toBeInTheDocument();
    // Load-bearing URL copy widget — admin needs the signup URL to send manually
    const urlEl = screen.getByTestId('invite-signup-url');
    expect(urlEl.textContent).toBe('https://app.example.com/signup?token=tok-abc');
    expect(screen.getByRole('button', { name: /^copy$/i })).toBeInTheDocument();
  });

  it('Send another invite resets the form view and clears fields', async () => {
    installFetch((init) => {
      if (init?.method === 'POST') return jsonResponse(successResponse);
      return jsonResponse({}, 404);
    });
    renderPage();
    const emailInput = document.getElementById('email') as HTMLInputElement;
    const tenantInput = document.getElementById('tenant') as HTMLInputElement;
    await userEvent.type(emailInput, 'jane@acmecorp.com');
    await userEvent.type(tenantInput, 'Acme Corp');
    await userEvent.click(screen.getByRole('button', { name: /send invitation/i }));
    await screen.findByRole('heading', { name: /invitation created/i });

    await userEvent.click(screen.getByRole('button', { name: /send another invite/i }));

    // Form view restored
    expect(screen.getByText(/new invitation/i)).toBeInTheDocument();
    // Fields cleared
    expect((document.getElementById('email') as HTMLInputElement).value).toBe('');
    expect((document.getElementById('tenant') as HTMLInputElement).value).toBe('');
  });

  it('500 from POST renders humanized FormError, not raw error text', async () => {
    installFetch((init) => {
      if (init?.method === 'POST') return jsonResponse({ detail: 'server down' }, 500);
      return jsonResponse({}, 404);
    });
    renderPage();
    await userEvent.type(document.getElementById('email') as HTMLInputElement, 'jane@acmecorp.com');
    await userEvent.type(document.getElementById('tenant') as HTMLInputElement, 'Acme Corp');
    await userEvent.click(screen.getByRole('button', { name: /send invitation/i }));

    expect(await screen.findByText(/something went wrong on our side/i)).toBeInTheDocument();
    // No leak of the raw 500 string into the rendered alert
    expect(screen.queryByText(/^500:/)).not.toBeInTheDocument();
  });
});
