import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { FormError } from './FormError';

function renderError(props: React.ComponentProps<typeof FormError>) {
  return render(
    <MemoryRouter>
      <FormError {...props} />
    </MemoryRouter>,
  );
}

describe('FormError', () => {
  it('renders nothing when status is null and detail is empty', () => {
    const { container } = renderError({ status: null });
    expect(container.firstChild).toBeNull();
  });

  it('renders nothing when status is undefined and detail is undefined', () => {
    const { container } = renderError({ status: undefined });
    expect(container.firstChild).toBeNull();
  });

  it('renders Alert with humanized 401 message ("session expired")', () => {
    renderError({ status: 401 });
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText(/session expired/i)).toBeInTheDocument();
  });

  it('suppresses 401 "Sign in" action button when no onRetry is provided', () => {
    renderError({ status: 401 });
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();
  });

  it('renders 401 "Sign in" button when onRetry provided, and clicking calls onRetry', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    renderError({ status: 401, onRetry });

    const btn = screen.getByRole('button', { name: 'Sign in' });
    await user.click(btn);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('renders 500 "Reload page" button when onRetry provided', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    renderError({ status: 500, onRetry });

    expect(screen.getByText(/something went wrong on our side/i)).toBeInTheDocument();
    const btn = screen.getByRole('button', { name: 'Reload page' });
    await user.click(btn);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('passes 422 detail through verbatim when short', () => {
    renderError({ status: 422, detail: 'Source domain must be lowercase' });
    expect(screen.getByText('Source domain must be lowercase')).toBeInTheDocument();
    // No action for 422
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('does not render an action button for status with no humanizeError action (e.g. 409)', () => {
    renderError({ status: 409, onRetry: vi.fn() });
    expect(screen.getByText(/already exists/i)).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('renders a title when title prop provided', () => {
    renderError({ status: 401, title: 'Save failed' });
    expect(screen.getByText('Save failed')).toBeInTheDocument();
  });
});
