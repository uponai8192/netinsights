import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { AppShell } from './AppShell';

const logout = vi.fn();

vi.mock('@/auth/useAuth', () => ({
  useAuth: () => mockedUseAuth(),
}));

// AppShell now reads useImpersonation to decide between admin nav and
// tenant nav, and to render the banner. Tests default to inactive —
// banner-active and nav-swap behaviors are covered by ImpersonationBanner /
// AppShell-impersonation tests separately.
vi.mock('@/auth/impersonationContext', () => ({
  useImpersonation: () => ({
    status: { kind: 'inactive' },
    enter: vi.fn(),
    exit: vi.fn(),
    requestConfirm: vi.fn().mockResolvedValue(true),
  }),
}));

let currentMock: () => unknown = () => ({
  user: { email: 'tenant@example.com' },
  isAuthenticated: true,
  isLoading: false,
  roles: ['tenant_user'],
  tenantId: 'tenant-a',
  login: vi.fn(),
  logout,
  getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
});

function mockedUseAuth() {
  return currentMock();
}

function renderShell(opts: { roles: string[]; email?: string; initialPath?: string }) {
  currentMock = () => ({
    user: { email: opts.email ?? 'tenant@example.com' },
    isAuthenticated: true,
    isLoading: false,
    roles: opts.roles,
    tenantId: 'tenant-a',
    login: vi.fn(),
    logout,
    getAccessTokenSilently: vi.fn().mockResolvedValue('test-token'),
  });
  return render(
    <MemoryRouter initialEntries={[opts.initialPath ?? '/credentials']}>
      <Routes>
        <Route
          path="*"
          element={
            <AppShell>
              <p>page body</p>
            </AppShell>
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

describe('AppShell', () => {
  it('renders the UponAI logo linked to /', () => {
    renderShell({ roles: ['tenant_user'] });
    const logo = screen.getByRole('img', { name: /UponAI/i });
    expect(logo).toBeInTheDocument();
    expect(logo).toHaveAttribute('src', '/uponai-mark.png');
    const homeLink = screen.getByRole('link', { name: /UponAI — Home/i });
    expect(homeLink).toHaveAttribute('href', '/');
  });

  it('shows tenant nav links when role is tenant_user', () => {
    renderShell({ roles: ['tenant_user'] });
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    expect(within(nav).getByRole('link', { name: 'Credentials' })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Mappings' })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Settings' })).toBeInTheDocument();
    expect(within(nav).queryByRole('link', { name: /Invite Client/i })).not.toBeInTheDocument();
  });

  it('shows only admin nav links when role is uponai_admin', () => {
    renderShell({ roles: ['uponai_admin'] });
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    expect(within(nav).getByRole('link', { name: 'Invite Client' })).toBeInTheDocument();
    expect(within(nav).queryByRole('link', { name: 'Credentials' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('link', { name: 'Mappings' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('link', { name: 'Settings' })).not.toBeInTheDocument();
  });

  it('marks the active nav link with aria-current', () => {
    renderShell({ roles: ['tenant_user'], initialPath: '/mappings' });
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    const active = within(nav).getByRole('link', { name: 'Mappings' });
    expect(active).toHaveAttribute('aria-current', 'page');
    const inactive = within(nav).getByRole('link', { name: 'Credentials' });
    expect(inactive).not.toHaveAttribute('aria-current');
  });

  it('active nav link uses bg-primary/10 (refreshed pill treatment, not bg-accent)', () => {
    renderShell({ roles: ['tenant_user'], initialPath: '/credentials' });
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    const active = within(nav).getByRole('link', { name: 'Credentials' });
    expect(active.className).toMatch(/bg-primary\/10/);
    expect(active.className).not.toMatch(/bg-accent\b/);
  });

  it('avatar uses h-12 w-12 (48px, matching the mark logo)', () => {
    renderShell({ roles: ['tenant_user'] });
    const trigger = screen.getByRole('button', { name: /Open user menu/i });
    // The Avatar primitive sits inside the trigger button.
    const avatar = trigger.querySelector('[class*="rounded-full"]');
    expect(avatar?.className).toMatch(/h-12/);
    expect(avatar?.className).toMatch(/w-12/);
  });

  it('avatar fallback uses bg-primary (UponAI Blue brand fill)', () => {
    renderShell({ roles: ['tenant_user'], email: 'rachel@example.com' });
    // The fallback is the element rendering the initial "R" text.
    const initial = screen.getByText('R');
    expect(initial.className).toMatch(/bg-primary/);
  });

  it('treats nested paths as active (e.g. /mappings/new highlights Mappings)', () => {
    renderShell({ roles: ['tenant_user'], initialPath: '/mappings/new' });
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    expect(within(nav).getByRole('link', { name: 'Mappings' })).toHaveAttribute(
      'aria-current',
      'page',
    );
  });

  it('user menu opens, shows email, and Sign out triggers logout', async () => {
    const user = userEvent.setup();
    logout.mockClear();
    renderShell({ roles: ['tenant_user'], email: 'me@example.com' });

    const trigger = screen.getByRole('button', { name: /Open user menu/i });
    await user.click(trigger);

    expect(await screen.findByText('me@example.com')).toBeInTheDocument();
    expect(screen.getByText(/Signed in as/i)).toBeInTheDocument();

    const signOut = screen.getByRole('menuitem', { name: 'Sign out' });
    await user.click(signOut);
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it('avatar fallback shows the email initial', () => {
    renderShell({ roles: ['tenant_user'], email: 'rachel@example.com' });
    expect(screen.getByText('R')).toBeInTheDocument();
  });

  it('renders the wrapped page body', () => {
    renderShell({ roles: ['tenant_user'] });
    expect(screen.getByText('page body')).toBeInTheDocument();
  });
});
