import { describe, expect, it } from 'vitest';

import { relativeTimeFromIso } from './relativeTime';

describe('relativeTimeFromIso', () => {
  const now = new Date('2026-05-13T12:00:00Z');

  it('formats seconds-ago', () => {
    const iso = new Date(now.getTime() - 5_000).toISOString();
    expect(relativeTimeFromIso(iso, now)).toMatch(/second/);
  });

  it('formats minutes-ago', () => {
    const iso = new Date(now.getTime() - 2 * 60_000).toISOString();
    expect(relativeTimeFromIso(iso, now)).toMatch(/2 minutes ago/);
  });

  it('formats hours-ago', () => {
    const iso = new Date(now.getTime() - 3 * 60 * 60_000).toISOString();
    expect(relativeTimeFromIso(iso, now)).toMatch(/3 hours ago/);
  });

  it('formats future times', () => {
    const iso = new Date(now.getTime() + 5 * 60_000).toISOString();
    expect(relativeTimeFromIso(iso, now)).toMatch(/in 5 minutes/);
  });

  it('falls back to absolute date past 30 days', () => {
    const iso = new Date(now.getTime() - 60 * 24 * 60 * 60_000).toISOString();
    const result = relativeTimeFromIso(iso, now);
    // Locale-dependent format; just confirm it does NOT include "days ago".
    expect(result).not.toMatch(/days ago/);
    expect(result).toMatch(/2026|2025/);
  });
});
