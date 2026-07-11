import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { RequireTenantUser } from './RequireTenantUser';

let currentMock: () => unknown = () => ({});
let impersonationMock: () => { status: { kind: string } } = () => ({
  status: { kind: 'inactive' },
});

vi.mock('./useAuth', () => ({
  useAuth: () => currentMock(),
}));

vi.mock('./impersonationContext', () => ({
  useImpersonation: () => impersonationMock(),
}));

function setAuth(opts: { roles: string[]; isLoading?: boolean; isAuthenticated?: boolean }) {
  currentMock = () => ({
    user: { email: 'someone@example.com' },
    isAuthenticated: opts.isAuthenticated ?? true,
    isLoading: opts.isLoading ?? false,
    roles: opts.roles,
    tenantId: 'tenant-a',
    login: vi.fn(),
    logout: vi.fn(),
    getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
  });
}

function renderGuard(children: React.ReactNode = <p>protected content</p>) {
  return render(
    <MemoryRouter>
      <RequireTenantUser>{children}</RequireTenantUser>
    </MemoryRouter>,
  );
}

describe('RequireTenantUser', () => {
  it('renders children when role is tenant_user', () => {
    setAuth({ roles: ['tenant_user'] });
    renderGuard();
    expect(screen.getByText('protected content')).toBeInTheDocument();
    expect(screen.queryByText(/Client account required/i)).not.toBeInTheDocument();
  });

  it('renders AccessDenied when role is uponai_admin (no tenant_user, no impersonation)', () => {
    setAuth({ roles: ['uponai_admin'] });
    renderGuard();
    expect(screen.queryByText('protected content')).not.toBeInTheDocument();
    // Phase 1.7.2 — admin-specific copy now points them at the tenant selector
    // instead of dead-ending at "Go to dashboard".
    expect(screen.getByText(/Choose a tenant first/i)).toBeInTheDocument();
  });

  it('renders children when admin is impersonating (Phase 1.7.2 widening)', () => {
    setAuth({ roles: ['uponai_admin'] });
    impersonationMock = () => ({ status: { kind: 'active' } });
    renderGuard();
    expect(screen.getByText('protected content')).toBeInTheDocument();
    // Restore for following tests.
    impersonationMock = () => ({ status: { kind: 'inactive' } });
  });

  it('renders AccessDenied when role array is empty', () => {
    setAuth({ roles: [] });
    renderGuard();
    expect(screen.queryByText('protected content')).not.toBeInTheDocument();
    // Empty roles ⇒ not admin ⇒ original tenant-user copy still applies.
    expect(screen.getByText(/Client account required/i)).toBeInTheDocument();
  });

  it('shows loading state and renders neither children nor AccessDenied while auth loads', () => {
    setAuth({ roles: [], isLoading: true });
    renderGuard();
    expect(screen.queryByText('protected content')).not.toBeInTheDocument();
    expect(screen.queryByText(/Client account required/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Loading/i)).toBeInTheDocument();
  });

  it('AccessDenied shows the full lockup logo (/uponai-logo.png)', () => {
    setAuth({ roles: ['uponai_admin'] });
    renderGuard();
    const logo = screen.getByRole('img', { name: /UponAI/i });
    expect(logo).toHaveAttribute('src', '/uponai-logo.png');
  });

  it('AccessDenied for admin has Phase 1.7.2 tenant-selector copy', () => {
    setAuth({ roles: ['uponai_admin'] });
    renderGuard();
    expect(screen.getByText('Choose a tenant first')).toBeInTheDocument();
    expect(screen.getByText(/operates within a tenant's workspace/i)).toBeInTheDocument();
  });

  it('AccessDenied for non-admin keeps the original "Client account required" copy', () => {
    setAuth({ roles: [] });
    renderGuard();
    expect(screen.getByText('Client account required')).toBeInTheDocument();
    expect(screen.getByText(/only available to client accounts/i)).toBeInTheDocument();
  });

  it('AccessDenied admin link points to the tenant selector', () => {
    setAuth({ roles: ['uponai_admin'] });
    renderGuard();
    const link = screen.getByRole('link', { name: 'Choose tenant' });
    expect(link).toHaveAttribute('href', '/admin/tenants');
  });

  it('AccessDenied non-admin link points back to /', () => {
    setAuth({ roles: [] });
    renderGuard();
    const link = screen.getByRole('link', { name: 'Go to dashboard' });
    expect(link).toHaveAttribute('href', '/');
  });
});
