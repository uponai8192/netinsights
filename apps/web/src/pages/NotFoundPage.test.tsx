import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import { NotFoundPage } from './NotFoundPage';

function LocationProbe({
  onLocation,
}: {
  onLocation: (l: ReturnType<typeof useLocation>) => void;
}) {
  const loc = useLocation();
  onLocation(loc);
  return null;
}

function renderPage(initialEntries: string[] = ['/this-does-not-exist']) {
  let lastLocation: ReturnType<typeof useLocation> | null = null;
  const ret = render(
    <MemoryRouter initialEntries={initialEntries}>
      <Routes>
        <Route path="/" element={<LocationProbe onLocation={(l) => (lastLocation = l)} />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </MemoryRouter>,
  );
  return { ...ret, getLocation: () => lastLocation };
}

describe('NotFoundPage', () => {
  it('renders heading "Page not found"', () => {
    renderPage();
    expect(screen.getByRole('heading', { level: 1, name: /page not found/i })).toBeInTheDocument();
  });

  it('renders the FileQuestion icon via data-testid', () => {
    renderPage();
    expect(screen.getByTestId('not-found-icon')).toBeInTheDocument();
  });

  it('renders friendly subtitle copy mentioning "moved" or "stale"', () => {
    renderPage();
    expect(screen.getByText(/moved.*stale|stale.*moved/i)).toBeInTheDocument();
  });

  it('renders mark logo with /uponai-mark.png src', () => {
    renderPage();
    const logo = screen.getByRole('img', { name: /UponAI/i });
    expect(logo).toHaveAttribute('src', '/uponai-mark.png');
  });

  it('"Go to dashboard" link points to /', () => {
    renderPage();
    const link = screen.getByRole('link', { name: /go to dashboard/i });
    expect(link).toHaveAttribute('href', '/');
  });

  it('"Go back" button is present', () => {
    renderPage();
    expect(screen.getByRole('button', { name: /go back/i })).toBeInTheDocument();
  });

  it('clicking "Go to dashboard" navigates to /', async () => {
    const user = userEvent.setup();
    const { getLocation } = renderPage();
    await user.click(screen.getByRole('link', { name: /go to dashboard/i }));
    expect(getLocation()?.pathname).toBe('/');
  });
});
