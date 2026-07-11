import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { HomePage } from './HomePage';

const login = vi.fn();

let currentMock: () => unknown = () => ({});

vi.mock('@/auth/useAuth', () => ({
  useAuth: () => currentMock(),
}));

// HomePage's authenticated branch renders <AppShell>, which now consumes
// useImpersonation. Stub as inactive — banner/swap tests live alongside
// the impersonation components.
vi.mock('@/auth/impersonationContext', () => ({
  useImpersonation: () => ({
    status: { kind: 'inactive' },
    enter: vi.fn(),
    exit: vi.fn(),
    requestConfirm: vi.fn().mockResolvedValue(true),
  }),
}));

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function installFetch(handler: (call: FetchCall) => Response | Promise<Response>) {
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    return handler({ url: String(url), init });
  }) as unknown as typeof fetch;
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

function renderHome(opts: {
  authState: 'anonymous' | 'tenant' | 'admin' | 'loading';
  initialPath?: string;
  email?: string;
  name?: string;
}) {
  currentMock = () => {
    if (opts.authState === 'anonymous') {
      return {
        user: undefined,
        isAuthenticated: false,
        isLoading: false,
        roles: [],
        tenantId: null,
        login,
        logout: vi.fn(),
        getAccessTokenSilently: vi.fn(),
      };
    }
    if (opts.authState === 'loading') {
      return {
        user: undefined,
        isAuthenticated: false,
        isLoading: true,
        roles: [],
        tenantId: null,
        login,
        logout: vi.fn(),
        getAccessTokenSilently: vi.fn(),
      };
    }
    return {
      user: { email: opts.email ?? 'me@example.com', name: opts.name },
      isAuthenticated: true,
      isLoading: false,
      roles: opts.authState === 'admin' ? ['uponai_admin'] : ['tenant_user'],
      tenantId: 'tenant-a',
      login,
      logout: vi.fn(),
      getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
    };
  };
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[opts.initialPath ?? '/']}>
        <Routes>
          <Route path="/" element={<HomePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  login.mockClear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('HomePage — anonymous landing', () => {
  it('renders sign-in landing without AppShell when unauthenticated', async () => {
    renderHome({ authState: 'anonymous' });
    expect(screen.getByText(/NetSapiens Migration Tool/i)).toBeInTheDocument();
    expect(screen.getByText(/Move a NetSapiens tenant/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    // No AppShell nav rendered when anonymous
    expect(screen.queryByRole('navigation', { name: 'Primary' })).not.toBeInTheDocument();
  });

  it('triggers login on Sign in click', async () => {
    const user = userEvent.setup();
    renderHome({ authState: 'anonymous' });
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(login).toHaveBeenCalledTimes(1);
  });

  it('shows loading skeleton when auth is loading', () => {
    renderHome({ authState: 'loading' });
    // Two skeletons in the loading state
    expect(screen.queryByText(/NetSapiens Migration Tool/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();
  });
});

describe('HomePage — tenant_user welcome dashboard', () => {
  it('renders three setup-status cards with humanized empty-state copy', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return Promise.resolve(jsonResponse([]));
      if (url.includes('/api/mappings')) return Promise.resolve(jsonResponse([]));
      if (url.includes('/api/tenant/settings'))
        return Promise.resolve(jsonResponse({ default_user_password: 'Welcome1' }));
      return Promise.resolve(jsonResponse({}, 404));
    });

    renderHome({ authState: 'tenant', name: 'Rachel Lee' });

    expect(await screen.findByText(/Welcome, Rachel/i)).toBeInTheDocument();
    expect(screen.getByText(/three steps/i)).toBeInTheDocument();
    // Card descriptions are unique to the dashboard section (not duplicated in nav)
    expect(screen.getByText(/NetSapiens API credentials/i)).toBeInTheDocument();
    expect(screen.getByText(/Which source domains move to/i)).toBeInTheDocument();
    expect(screen.getByText(/Workspace settings that apply/i)).toBeInTheDocument();

    expect(await screen.findByText(/0 of 2 configured/i)).toBeInTheDocument();
    expect(await screen.findByText(/No mappings defined yet/i)).toBeInTheDocument();
    expect(await screen.findByText(/Default user password set/i)).toBeInTheDocument();
  });

  it('reflects configured states when APIs return data', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) {
        return Promise.resolve(
          jsonResponse([
            { id: '1', role: 'source', label: 'src' },
            { id: '2', role: 'destination', label: 'dst' },
          ]),
        );
      }
      if (url.includes('/api/mappings')) {
        return Promise.resolve(jsonResponse([{ id: 'm1' }, { id: 'm2' }, { id: 'm3' }]));
      }
      if (url.includes('/api/tenant/settings')) {
        return Promise.resolve(jsonResponse({ default_user_password: 'MyPass' }));
      }
      return Promise.resolve(jsonResponse({}, 404));
    });

    renderHome({ authState: 'tenant' });
    expect(
      await screen.findByText(/Source and destination credentials configured/i),
    ).toBeInTheDocument();
    expect(await screen.findByText(/3 domain mappings defined/i)).toBeInTheDocument();
  });

  it('falls back to email-prefix when given_name and name are absent', async () => {
    installFetch(() => Promise.resolve(jsonResponse([])));
    renderHome({ authState: 'tenant', email: 'jody@uponai.com' });
    expect(await screen.findByText(/Welcome, jody\./i)).toBeInTheDocument();
  });

  it('shows SignupSuccessBanner when ?signup=success is present', async () => {
    installFetch(() => Promise.resolve(jsonResponse([])));
    renderHome({ authState: 'tenant', initialPath: '/?signup=success' });
    expect(await screen.findByText(/Signup complete/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Dismiss' })).toBeInTheDocument();
  });

  it('does NOT render any JSON dump or "Phase 1 scaffold" string', async () => {
    installFetch(() => Promise.resolve(jsonResponse([])));
    renderHome({ authState: 'tenant' });
    await waitFor(() => {
      expect(screen.getByText(/Welcome,/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Phase 1 scaffold/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Backend health/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Current user/i)).not.toBeInTheDocument();
    expect(document.querySelector('pre')).toBeNull();
  });

  it('renders three card icons (KeyRound, ArrowLeftRight, Settings)', async () => {
    installFetch(() => Promise.resolve(jsonResponse([])));
    renderHome({ authState: 'tenant' });
    await screen.findByText(/Welcome,/i);
    // Per the 1.6b-i discipline: query icons by data-testid, not lucide class
    // names (which change between lucide versions).
    const icons = await screen.findAllByTestId('card-icon');
    expect(icons).toHaveLength(3);
  });

  it('shows configured checkmark badge on Credentials card when source + destination present', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) {
        return Promise.resolve(
          jsonResponse([
            { id: '1', role: 'source', label: 'src' },
            { id: '2', role: 'destination', label: 'dst' },
          ]),
        );
      }
      if (url.includes('/api/mappings')) return Promise.resolve(jsonResponse([]));
      if (url.includes('/api/tenant/settings'))
        return Promise.resolve(jsonResponse({ default_user_password: 'Welcome1' }));
      return Promise.resolve(jsonResponse({}, 404));
    });
    renderHome({ authState: 'tenant' });
    // Settings card is always configured; Credentials configured in this fixture;
    // Mappings is NOT configured (empty array). So exactly 2 badges expected.
    await screen.findByText(/Source and destination credentials configured/i);
    const badges = screen.queryAllByTestId('card-configured-badge');
    expect(badges).toHaveLength(2);
  });

  it('hides configured badge on Mappings card when no mappings defined', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return Promise.resolve(jsonResponse([]));
      if (url.includes('/api/mappings')) return Promise.resolve(jsonResponse([]));
      if (url.includes('/api/tenant/settings'))
        return Promise.resolve(jsonResponse({ default_user_password: 'Welcome1' }));
      return Promise.resolve(jsonResponse({}, 404));
    });
    renderHome({ authState: 'tenant' });
    // Credentials NOT configured (empty), Mappings NOT configured (empty),
    // Settings IS configured (query resolves successfully). Exactly 1 badge.
    await screen.findByText(/No mappings defined yet/i);
    const badges = screen.queryAllByTestId('card-configured-badge');
    expect(badges).toHaveLength(1);
  });

  it('shows all three configured badges when all three APIs return populated data', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) {
        return Promise.resolve(
          jsonResponse([
            { id: '1', role: 'source', label: 'src' },
            { id: '2', role: 'destination', label: 'dst' },
          ]),
        );
      }
      if (url.includes('/api/mappings')) {
        return Promise.resolve(jsonResponse([{ id: 'm1' }]));
      }
      if (url.includes('/api/tenant/settings')) {
        return Promise.resolve(jsonResponse({ default_user_password: 'Welcome1' }));
      }
      return Promise.resolve(jsonResponse({}, 404));
    });
    renderHome({ authState: 'tenant' });
    await screen.findByText(/Source and destination credentials configured/i);
    const badges = screen.queryAllByTestId('card-configured-badge');
    expect(badges).toHaveLength(3);
  });

  it('shows no configured badges before APIs resolve (all loading)', async () => {
    // Hang every fetch — queries stay pending; configured flags compute to false.
    installFetch(() => new Promise(() => undefined as never));
    renderHome({ authState: 'tenant' });
    await screen.findByText(/Welcome,/i);
    const badges = screen.queryAllByTestId('card-configured-badge');
    expect(badges).toHaveLength(0);
  });

  it('Settings card stays "not configured" while its query is pending', async () => {
    // Resolve credentials + mappings normally; hang the settings request only.
    installFetch(({ url }) => {
      if (url.includes('/api/tenant/settings')) {
        return new Promise(() => undefined as never);
      }
      return Promise.resolve(jsonResponse([]));
    });
    renderHome({ authState: 'tenant' });
    await screen.findByText(/No mappings defined yet/i);
    // Credentials empty → not configured. Mappings empty → not configured.
    // Settings query still pending → not configured. So 0 badges.
    const badges = screen.queryAllByTestId('card-configured-badge');
    expect(badges).toHaveLength(0);
  });
});

describe('HomePage — uponai_admin welcome', () => {
  it('renders Invite a new client card and NO tenant setup cards', async () => {
    installFetch(() => Promise.resolve(jsonResponse([])));
    renderHome({ authState: 'admin', name: 'Jody Gonzales' });

    expect(await screen.findByText(/Welcome, Jody/i)).toBeInTheDocument();
    expect(screen.getByText(/Invite a new client/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Send invite' })).toBeInTheDocument();
    expect(screen.queryByText('Credentials')).not.toBeInTheDocument();
    expect(screen.queryByText('Mappings')).not.toBeInTheDocument();
    expect(screen.queryByText('Settings')).not.toBeInTheDocument();
  });
});
