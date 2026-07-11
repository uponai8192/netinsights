import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FormCallout } from './FormCallout';

describe('FormCallout', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it('renders title and children when not dismissed', () => {
    render(
      <FormCallout title="What this form does" storageKey="test-key-1">
        <p>Example body content.</p>
      </FormCallout>,
    );
    expect(screen.getByText('What this form does')).toBeInTheDocument();
    expect(screen.getByText('Example body content.')).toBeInTheDocument();
  });

  it('renders the default Lightbulb icon when no icon prop given', () => {
    const { container } = render(
      <FormCallout title="t" storageKey="test-key-2">
        body
      </FormCallout>,
    );
    // lucide-react renders an svg with lucide class signature; assert one is present
    const svg = container.querySelector('svg.lucide-lightbulb, svg[class*="lightbulb"]');
    expect(svg).not.toBeNull();
  });

  it('respects custom icon prop', () => {
    render(
      <FormCallout
        title="t"
        storageKey="test-key-3"
        icon={<span data-testid="custom-icon">🎯</span>}
      >
        body
      </FormCallout>,
    );
    expect(screen.getByTestId('custom-icon')).toBeInTheDocument();
  });

  it('dismiss button hides the component after animation', async () => {
    const user = userEvent.setup();
    render(
      <FormCallout title="dismiss-me" storageKey="test-key-4">
        body
      </FormCallout>,
    );
    expect(screen.getByText('dismiss-me')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /dismiss this help message/i }));

    await waitFor(() => {
      expect(screen.queryByText('dismiss-me')).not.toBeInTheDocument();
    });
  });

  it('writes "true" to localStorage[storageKey] on dismiss', async () => {
    const user = userEvent.setup();
    render(
      <FormCallout title="t" storageKey="persisted-key">
        body
      </FormCallout>,
    );
    await user.click(screen.getByRole('button', { name: /dismiss this help message/i }));
    expect(window.localStorage.getItem('persisted-key')).toBe('true');
  });

  it('does not render when localStorage[storageKey] is already "true" on mount', () => {
    window.localStorage.setItem('preexisting-key', 'true');
    render(
      <FormCallout title="should-not-show" storageKey="preexisting-key">
        body
      </FormCallout>,
    );
    expect(screen.queryByText('should-not-show')).not.toBeInTheDocument();
  });

  it('still dismisses gracefully when localStorage.setItem throws', async () => {
    const user = userEvent.setup();
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError');
    });

    render(
      <FormCallout title="private-mode-test" storageKey="will-throw-key">
        body
      </FormCallout>,
    );
    expect(screen.getByText('private-mode-test')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /dismiss this help message/i }));

    await waitFor(() => {
      expect(screen.queryByText('private-mode-test')).not.toBeInTheDocument();
    });

    expect(setItemSpy).toHaveBeenCalled();
  });

  it('has accessible role="region" with aria-labelledby tied to title', () => {
    render(
      <FormCallout title="Accessible Title" storageKey="aria-key">
        body
      </FormCallout>,
    );
    const region = screen.getByRole('region', { name: 'Accessible Title' });
    expect(region).toBeInTheDocument();
  });
});
