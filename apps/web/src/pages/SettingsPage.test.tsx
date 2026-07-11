import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SettingsPage } from './SettingsPage';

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

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: '',
    text: () => Promise.resolve(JSON.stringify(body)),
    json: () => Promise.resolve(body),
  } as Response;
}

/** Default tenant-settings shape (Phase 4-MVP). Tests that only care
 *  about default_user_password use the helper with `overrides`. */
function tenantSettings(overrides: Partial<Record<string, unknown>> = {}): Record<string, unknown> {
  return {
    default_user_password: 'Welcome1',
    cloud_softphone_cid: null,
    outbound_proxy_server: null,
    smtp_from_address: null,
    smtp_hostname: null,
    smtp_port: null,
    smtp_username: null,
    smtp_password_set: false,
    ...overrides,
  };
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

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/settings']}>
        <Routes>
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const passwordInput = (): HTMLInputElement => {
  const el = document.getElementById('default_user_password');
  if (!el) throw new Error('#default_user_password not in DOM');
  return el as HTMLInputElement;
};

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('SettingsPage', () => {
  it('renders loading skeleton initially', () => {
    installFetch(() => new Promise(() => undefined as never));
    renderPage();
    expect(screen.getByTestId('settings-loading')).toBeInTheDocument();
  });

  it('renders default password card with loaded value after query resolves', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    // shadcn CardTitle renders as a div (not a heading element), so query by
    // text. The card title text is what the user sees regardless of the
    // underlying tag.
    expect(screen.getByText(/default end-user password/i)).toBeInTheDocument();
  });

  it('save button disabled when value unchanged', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    expect(screen.getByTestId('save-default-password')).toBeDisabled();
  });

  it('save button enabled after editing field', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    await userEvent.type(passwordInput(), 'X');
    expect(screen.getByTestId('save-default-password')).toBeEnabled();
  });

  it('show/hide toggle reveals masked input', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    const input = passwordInput();
    expect(input.type).toBe('password');
    // The SmtpOverrideCard renders a second show/hide pair, so scope
    // the toggle lookup to the password input's immediate wrapper
    // (the .relative parent that holds input + button).
    const toggle = () => {
      const btn = input.parentElement?.querySelector('button');
      if (!btn) throw new Error('show/hide button not found next to default password input');
      return btn;
    };
    await userEvent.click(toggle());
    expect(input.type).toBe('text');
    await userEvent.click(toggle());
    expect(input.type).toBe('password');
  });

  it('clicking save triggers PATCH and shows success banner', async () => {
    let patched = false;
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        patched = true;
        return jsonResponse(tenantSettings({ default_user_password: 'NewPass2026' }));
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), 'NewPass2026');
    await userEvent.click(screen.getByTestId('save-default-password'));

    await waitFor(() => expect(patched).toBe(true));
    expect(await screen.findByText('Settings saved')).toBeInTheDocument();
  });

  it('save success updates the displayed current value', async () => {
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        return jsonResponse(tenantSettings({ default_user_password: 'NewPass2026' }));
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), 'NewPass2026');
    await userEvent.click(screen.getByTestId('save-default-password'));
    await screen.findByText('Settings saved');

    // Save button should be disabled again (no longer dirty).
    expect(screen.getByTestId('save-default-password')).toBeDisabled();
    expect(passwordInput().value).toBe('NewPass2026');
  });

  it('save failure shows error banner with server detail', async () => {
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        return jsonResponse({ detail: 'server error' }, 500);
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.type(passwordInput(), 'X');
    await userEvent.click(screen.getByTestId('save-default-password'));

    // FormError + humanizeError render humanized 500 copy, not the raw detail.
    expect(await screen.findByText(/something went wrong on our side/i)).toBeInTheDocument();
    // Local edits preserved through failure.
    expect(passwordInput().value).toBe('Welcome1X');
  });

  it('length warning appears when value < 8 chars', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), 'short');
    expect(screen.getByText(/we recommend at least 8 characters/i)).toBeInTheDocument();
  });

  it('length warning does NOT block submission', async () => {
    installFetch(() => jsonResponse(tenantSettings()));
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));
    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), 'short');
    expect(screen.getByTestId('save-default-password')).toBeEnabled();
  });

  // ----- plaintext-leak canary -----

  it('password value does not leak into success banner text', async () => {
    const NEEDLE = 'S3CRET-needle-do-not-leak';
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        return jsonResponse(tenantSettings({ default_user_password: NEEDLE }));
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), NEEDLE);
    await userEvent.click(screen.getByTestId('save-default-password'));

    const banner = await screen.findByRole('alert');
    expect(banner.textContent).not.toContain(NEEDLE);
    expect(banner.textContent).toMatch(/Settings saved/);
  });

  it('password value does not leak into error banner text', async () => {
    const NEEDLE = 'S3CRET-needle-do-not-leak';
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        return jsonResponse({ detail: 'unprocessable' }, 422);
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), NEEDLE);
    await userEvent.click(screen.getByTestId('save-default-password'));

    // FormError + humanizeError now renders 422 detail verbatim (short detail
    // passthrough); the legacy "Save failed: ${detail}" prefix is gone.
    const banner = await screen.findByRole('alert');
    expect(banner.textContent).not.toContain(NEEDLE);
    expect(banner.textContent).toMatch(/unprocessable/);
  });

  it('password appears in input value but not in any visible text node', async () => {
    // Positive: input field carries the needle (correct behavior — user can
    // see what they saved). Negative: no rendered text node contains it.
    // `document.body.innerText` excludes input element values, so it's the
    // right surface to check for accidental text-node leaks.
    const NEEDLE = 'S3CRET-needle-do-not-leak';
    installFetch((call) => {
      if (call.init?.method === 'PATCH') {
        return jsonResponse(tenantSettings({ default_user_password: NEEDLE }));
      }
      return jsonResponse(tenantSettings());
    });
    renderPage();
    await waitFor(() => expect(passwordInput().value).toBe('Welcome1'));

    await userEvent.clear(passwordInput());
    await userEvent.type(passwordInput(), NEEDLE);
    await userEvent.click(screen.getByTestId('save-default-password'));
    await screen.findByText('Settings saved');

    // Positive: the value sits in the input element.
    expect(passwordInput().value).toBe(NEEDLE);
    // Negative: no visible text node should contain the needle. jsdom does
    // not implement innerText perfectly; walk text nodes directly.
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node) {
      expect(node.textContent ?? '').not.toContain(NEEDLE);
      node = walker.nextNode();
    }
  });
});
