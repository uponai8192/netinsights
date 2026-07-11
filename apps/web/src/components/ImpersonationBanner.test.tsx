/**
 * Phase 1.7.2 — ImpersonationBanner rendering tests.
 *
 * Each test stubs useImpersonation with a specific status shape and
 * asserts the banner DOM, the data-impersonation-state attribute, and
 * the presence/absence of Exit / Re-enter affordances. The banner is
 * the visual fail-safe of the whole impersonation scheme; if it
 * silently fails to render when status is active, the operator can
 * mistake which tenant they're acting on.
 */

import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { ImpersonationBanner } from './ImpersonationBanner';

let impersonationMock: () => {
  status: unknown;
  exit: () => void;
} = () => ({
  status: { kind: 'inactive' },
  exit: vi.fn(),
});

vi.mock('@/auth/impersonationContext', () => ({
  useImpersonation: () => impersonationMock(),
}));

function withRouter(ui: React.ReactNode) {
  return render(<MemoryRouter>{ui}</MemoryRouter>);
}

describe('ImpersonationBanner', () => {
  it('renders nothing when status is inactive', () => {
    impersonationMock = () => ({ status: { kind: 'inactive' }, exit: vi.fn() });
    const { container } = withRouter(<ImpersonationBanner />);
    expect(container.querySelector('[data-testid="impersonation-banner"]')).toBeNull();
  });

  it('renders the amber active banner with tenant name + Exit when active', () => {
    impersonationMock = () => ({
      status: {
        kind: 'active',
        ctx: {
          tenantId: 't1',
          tenantName: 'AxtelConsulting',
          tenantSlug: 'axtel',
          enteredAt: new Date().toISOString(),
          confirmed: false,
        },
      },
      exit: vi.fn(),
    });
    withRouter(<ImpersonationBanner />);
    const banner = screen.getByTestId('impersonation-banner');
    expect(banner.dataset.impersonationState).toBe('active');
    expect(screen.getByText('AxtelConsulting')).toBeInTheDocument();
    expect(screen.getByText(/axtel/)).toBeInTheDocument();
    expect(screen.getByTestId('impersonation-exit')).toBeInTheDocument();
  });

  it('renders the red expired banner with Re-enter CTA when status is expired', () => {
    impersonationMock = () => ({
      status: { kind: 'expired', previous: { tenantId: 't1', tenantName: 'Axtel' } },
      exit: vi.fn(),
    });
    withRouter(<ImpersonationBanner />);
    const banner = screen.getByTestId('impersonation-banner');
    expect(banner.dataset.impersonationState).toBe('expired');
    expect(screen.getByText(/expired \(2h limit\)/i)).toBeInTheDocument();
    const cta = screen.getByTestId('impersonation-reenter');
    expect(cta).toHaveAttribute('href', '/admin/tenants');
  });

  it('renders the red mismatched banner when stale context was cleared', () => {
    impersonationMock = () => ({
      status: { kind: 'mismatched', previous: { tenantId: 't1', tenantName: 'Axtel' } },
      exit: vi.fn(),
    });
    withRouter(<ImpersonationBanner />);
    const banner = screen.getByTestId('impersonation-banner');
    expect(banner.dataset.impersonationState).toBe('mismatched');
    expect(screen.getByText(/carried impersonation state/i)).toBeInTheDocument();
  });

  it('Exit button calls the provider exit() callback', async () => {
    const exit = vi.fn();
    impersonationMock = () => ({
      status: {
        kind: 'active',
        ctx: {
          tenantId: 't1',
          tenantName: 'Axtel',
          tenantSlug: 'axtel',
          enteredAt: new Date().toISOString(),
          confirmed: false,
        },
      },
      exit,
    });
    const user = (await import('@testing-library/user-event')).default.setup();
    withRouter(<ImpersonationBanner />);
    await user.click(screen.getByTestId('impersonation-exit'));
    expect(exit).toHaveBeenCalled();
  });
});
