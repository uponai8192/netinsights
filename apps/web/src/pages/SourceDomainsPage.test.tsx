import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SourceDomainsPage } from './SourceDomainsPage';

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

function makeCredential(overrides: Record<string, unknown> = {}) {
  return {
    id: 'cred-source-1',
    label: 'AxtelConsulting source',
    role: 'source',
    base_url: 'https://portal.viirtue.com/ns-api/v2',
    auth_method: 'oauth2_password_grant',
    last_validated_at: '2026-05-22T10:00:00Z',
    last_validation_error: null,
    rate_limit_rps: null,
    rate_limit_burst: null,
    created_at: '2026-05-22T10:00:00Z',
    updated_at: '2026-05-22T10:00:00Z',
    ...overrides,
  };
}

function makeMapping(overrides: Record<string, unknown> = {}) {
  return {
    id: 'm-1',
    source_domain: 'abcrefrigeration.com',
    destination_domain: 'abcrefrigeration.com.myvoip',
    same_domain_name: false,
    postscript_strategy: 'keep',
    source_postscript: null,
    destination_postscript: null,
    notes: null,
    created_by_user_id: 'user-1',
    created_at: '2026-05-22T10:00:00Z',
    updated_at: '2026-05-22T10:00:00Z',
    ...overrides,
  };
}

function makeSourceDomain(overrides: Record<string, unknown> = {}) {
  return {
    domain: 'example.com',
    reseller: 'AxtelConsulting',
    description: 'Example',
    domain_type: 'Standard',
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/source-domains']}>
        <Routes>
          <Route path="/source-domains" element={<SourceDomainsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

interface FetchCall {
  url: string;
}

function installFetch(handler: (call: FetchCall) => Response | Promise<Response>) {
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => handler({ url: String(url) }));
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

beforeEach(() => {
  vi.useRealTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('SourceDomainsPage', () => {
  it('shows the empty-credentials alert when the tenant has no source credentials', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      return jsonResponse({}, 404);
    });
    renderPage();
    await waitFor(() =>
      expect(screen.getByText(/any source credentials yet/i)).toBeInTheDocument(),
    );
    // No fetch to /api/source-domains while no credential is picked.
    const calls = (globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls;
    expect(calls.some(([u]) => String(u).includes('/api/source-domains'))).toBe(false);
  });

  it('does not call /api/source-domains until a credential is selected', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) {
        throw new Error('should not have called source-domains yet');
      }
      return jsonResponse({}, 404);
    });
    renderPage();
    await waitFor(() =>
      expect(screen.getByText(/Choose a source credential/i)).toBeInTheDocument(),
    );
  });

  it('renders the domain list at AxtelConsulting scale (602 rows, the live smoke cardinality)', async () => {
    // The 2-vi.1 smoke proved the abc reseller cred returns 602 domains
    // live. Use that exact cardinality here so a rendering regression at
    // real scale fails the suite, not a manual browser test.
    const large = Array.from({ length: 602 }, (_, i) =>
      makeSourceDomain({ domain: `customer-${i}.example.com`, description: `Customer ${i}` }),
    );
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) return jsonResponse(large);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    // Open the credential selector and pick the only option.
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    // All 602 rows render, count label reflects total.
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(602), {
      timeout: 5000,
    });
    expect(screen.getByText(/602 domains/i)).toBeInTheDocument();
  });

  it('client-side filter narrows the visible list', async () => {
    const list = [
      makeSourceDomain({ domain: 'abcrefrigeration.com', description: 'ABC' }),
      makeSourceDomain({ domain: 'myvoip.mv', description: 'MyVoip' }),
      makeSourceDomain({ domain: 'westico.com', description: 'Westico Energy' }),
    ];
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) return jsonResponse(list);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(3));

    const filter = screen.getByRole('searchbox', { name: /filter source domains/i });
    await user.type(filter, 'abc');

    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(1));
    expect(screen.getByText('abcrefrigeration.com')).toBeInTheDocument();
    expect(screen.getByText(/1 of 3/i)).toBeInTheDocument();

    // Filtering on description also works.
    await user.clear(filter);
    await user.type(filter, 'Energy');
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(1));
    expect(screen.getByText('westico.com')).toBeInTheDocument();
  });

  it('no-matches empty state appears when filter yields nothing', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains'))
        return jsonResponse([makeSourceDomain({ domain: 'foo.com' })]);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(1));
    const filter = screen.getByRole('searchbox', { name: /filter source domains/i });
    await user.type(filter, 'zzzzz');
    await waitFor(() => expect(screen.getByTestId('empty-state-no-matches')).toBeInTheDocument());
  });

  it('mapped domain shows the destination + "Edit mapping" link; unmapped shows "Configure" CTA', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings'))
        return jsonResponse([
          makeMapping({
            id: 'm-1',
            source_domain: 'abcrefrigeration.com',
            destination_domain: 'abcrefrigeration.com.myvoip',
          }),
        ]);
      if (url.includes('/api/source-domains'))
        return jsonResponse([
          makeSourceDomain({ domain: 'abcrefrigeration.com', description: 'ABC' }),
          makeSourceDomain({ domain: 'myvoip.mv', description: 'MyVoip' }),
        ]);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(2));

    // Mapped row.
    const mappedRow = screen
      .getAllByTestId('source-domain-row')
      .find((row) => row.getAttribute('data-domain') === 'abcrefrigeration.com');
    expect(mappedRow).toBeDefined();
    expect(within(mappedRow!).getByText(/Mapped/i)).toBeInTheDocument();
    expect(within(mappedRow!).getByText(/abcrefrigeration\.com\.myvoip/)).toBeInTheDocument();
    // Edit-mapping link; capture button is also present once 2-vi.3 wired
    // it on, so disambiguate by href instead of role-name alone.
    expect(within(mappedRow!).getByRole('link', { name: /^edit$/i })).toHaveAttribute(
      'href',
      '/mappings/m-1/edit',
    );

    // Unmapped row.
    const unmappedRow = screen
      .getAllByTestId('source-domain-row')
      .find((row) => row.getAttribute('data-domain') === 'myvoip.mv');
    expect(unmappedRow).toBeDefined();
    expect(within(unmappedRow!).getByText(/no mapping/i)).toBeInTheDocument();
    expect(within(unmappedRow!).getByRole('link', { name: /configure/i })).toHaveAttribute(
      'href',
      '/mappings/new',
    );
  });

  it('renders the error card when the source-domains fetch fails', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains'))
        return jsonResponse({ detail: 'Source platform rejected the credential' }, 502);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getByText(/Couldn't load domains/i)).toBeInTheDocument());
  });

  // ----- Phase 2-vi.2b: default-mapping panel + capture flow ---------------

  function defaultMappingResponse(overrides: Record<string, unknown> = {}) {
    return {
      credential_id: 'cred-1',
      destination_credential_id: null,
      same_domain_name: null,
      postscript_strategy: null,
      destination_postscript: null,
      is_configured: false,
      ...overrides,
    };
  }

  it('default-mapping panel shows "Not set" when the credential has no rule', async () => {
    installFetch(({ url }) => {
      if (url.includes('/default-mapping')) return jsonResponse(defaultMappingResponse());
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) return jsonResponse([]);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));

    const panel = await screen.findByTestId('default-mapping-panel');
    expect(within(panel).getByText(/Not set/)).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: /Set rule/i })).toBeInTheDocument();
  });

  it('default-mapping panel summarizes an existing keep-strategy rule', async () => {
    installFetch(({ url }) => {
      if (url.includes('/default-mapping'))
        return jsonResponse(
          defaultMappingResponse({
            same_domain_name: true,
            postscript_strategy: 'keep',
            is_configured: true,
          }),
        );
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) return jsonResponse([]);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));

    const panel = await screen.findByTestId('default-mapping-panel');
    expect(within(panel).getByText(/Keep postscript/)).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: /Edit/i })).toBeInTheDocument();
  });

  it('saving a default rule PUTs to the credential endpoint', async () => {
    const requests: { url: string; method: string; body: string | null }[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      requests.push({
        url,
        method: init?.method ?? 'GET',
        body: typeof init?.body === 'string' ? init.body : null,
      });
      if (url.includes('/default-mapping')) {
        if (init?.method === 'PUT') {
          return jsonResponse(
            defaultMappingResponse({
              same_domain_name: true,
              postscript_strategy: 'keep',
              is_configured: true,
            }),
          );
        }
        return jsonResponse(defaultMappingResponse());
      }
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains')) return jsonResponse([]);
      return jsonResponse({}, 404);
    }) as typeof fetch;

    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    const panel = await screen.findByTestId('default-mapping-panel');
    await user.click(within(panel).getByRole('button', { name: /Set rule/i }));
    await user.click(within(panel).getByRole('button', { name: /^Save$/i }));

    await waitFor(() => {
      expect(
        requests.some(
          (r) => r.method === 'PUT' && r.url.includes('/default-mapping') && r.body !== null,
        ),
      ).toBe(true);
    });
    const put = requests.find((r) => r.method === 'PUT' && r.url.includes('/default-mapping'))!;
    const payload = JSON.parse(put.body!) as Record<string, unknown>;
    expect(payload.same_domain_name).toBe(true);
    expect(payload.postscript_strategy).toBe('keep');
  });

  it('rows with no per-domain mapping show a Capture button when the default rule is set', async () => {
    installFetch(({ url }) => {
      if (url.includes('/default-mapping'))
        return jsonResponse(
          defaultMappingResponse({
            same_domain_name: true,
            postscript_strategy: 'keep',
            is_configured: true,
          }),
        );
      if (url.includes('/api/credentials')) return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      if (url.includes('/api/source-domains'))
        return jsonResponse([makeSourceDomain({ domain: 'abc.example.com' })]);
      return jsonResponse({}, 404);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(1));
    const row = screen.getByTestId('source-domain-row');
    expect(within(row).getByText(/Ready \(default rule\)/i)).toBeInTheDocument();
    expect(within(row).getByTestId('capture-button')).toBeInTheDocument();
  });

  it('Capture flow: capture-mapping → preflight-runs → poll → summary', async () => {
    let pollCount = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/default-mapping'))
        return jsonResponse(
          defaultMappingResponse({
            same_domain_name: true,
            postscript_strategy: 'keep',
            is_configured: true,
          }),
        );
      if (url.includes('/api/credentials') && method === 'GET' && !url.includes('default-mapping'))
        return jsonResponse([makeCredential({ id: 'cred-1' })]);
      if (url.includes('/api/mappings') && method === 'GET') return jsonResponse([]);
      if (url.includes('/api/source-domains/capture-mapping'))
        return jsonResponse({
          mapping_id: 'mapping-xyz',
          source_domain: 'abc.example.com',
          destination_domain: 'abc.example.com',
          same_domain_name: true,
          postscript_strategy: 'keep',
          destination_postscript: null,
          destination_credential_id: null,
          created: true,
        });
      if (url.includes('/api/source-domains'))
        return jsonResponse([makeSourceDomain({ domain: 'abc.example.com' })]);
      if (url.includes('/api/preflight-runs') && method === 'POST')
        return jsonResponse({ run_id: 'run-abc', status: 'pending' }, 202);
      if (url.includes('/api/preflight-runs/run-abc')) {
        pollCount += 1;
        // First poll: still running. Second: terminal.
        if (pollCount === 1) {
          return jsonResponse({
            id: 'run-abc',
            status: 'running',
            created_at: '2026-05-24T10:00:00Z',
            completed_at: null,
            error_message: null,
            warnings: [],
            domain: null,
            addresses: [],
            time_frames: [],
            phone_numbers: [],
            dial_rules: [],
            users: [],
            answer_rules: [],
            auto_attendants: [],
            call_queues: [],
            call_queue_agents: [],
            phones: [],
            user_devices: [],
            address_references: [],
            auto_attendant_menu_nodes: [],
          });
        }
        return jsonResponse({
          id: 'run-abc',
          status: 'completed',
          created_at: '2026-05-24T10:00:00Z',
          completed_at: '2026-05-24T10:00:05Z',
          error_message: null,
          warnings: [
            {
              warning_code: 'AA_TARGET_UNRESOLVABLE',
              severity: 'warn',
              entity_type: 'auto_attendant',
              entity_id: 'aa-1',
              message: 'Target user does not exist',
              raw_response: null,
            },
          ],
          domain: { source_domain: 'abc.example.com' },
          addresses: [{}, {}, {}],
          time_frames: [],
          phone_numbers: [{}],
          dial_rules: [],
          users: [{}, {}, {}, {}, {}],
          answer_rules: [],
          auto_attendants: [{}],
          call_queues: [],
          call_queue_agents: [],
          phones: [],
          user_devices: [{}, {}],
          address_references: [],
          auto_attendant_menu_nodes: [],
        });
      }
      return jsonResponse({}, 404);
    }) as typeof fetch;

    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await user.click(await screen.findByRole('option', { name: /AxtelConsulting source/i }));
    await waitFor(() => expect(screen.getAllByTestId('source-domain-row').length).toBe(1));
    const row = screen.getByTestId('source-domain-row');
    await user.click(within(row).getByTestId('capture-button'));

    // Poll interval is 2s — wait long enough for two polls (4-5s).
    await waitFor(() => expect(within(row).getByTestId('capture-summary')).toBeInTheDocument(), {
      timeout: 8000,
    });
    const summary = within(row).getByTestId('capture-summary');
    // The summary shows count-grid items as "Users 5", "Devices 2", etc.
    // Look up via the Users label and assert its sibling holds "5".
    expect(within(summary).getByText('Users').parentElement?.textContent).toMatch(/5/);
    expect(within(summary).getByText(/1 warning/i)).toBeInTheDocument();
    expect(within(summary).getByText(/AA_TARGET_UNRESOLVABLE/)).toBeInTheDocument();
  }, 15000);

  it('credential list excludes destination credentials', async () => {
    installFetch(({ url }) => {
      if (url.includes('/api/credentials'))
        return jsonResponse([
          makeCredential({ id: 'cred-src', label: 'Source A', role: 'source' }),
          makeCredential({ id: 'cred-dst', label: 'Atlantech dest', role: 'destination' }),
        ]);
      if (url.includes('/api/mappings')) return jsonResponse([]);
      return jsonResponse([]);
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('combobox', { name: /source credential/i }));
    await waitFor(() => {
      expect(screen.getByRole('option', { name: /Source A/i })).toBeInTheDocument();
    });
    expect(screen.queryByRole('option', { name: /Atlantech dest/i })).not.toBeInTheDocument();
  });
});
