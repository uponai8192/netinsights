import { describe, expect, it } from 'vitest';

import { humanizeError } from './humanizeError';

describe('humanizeError', () => {
  it('returns network-error message when status is null', () => {
    const result = humanizeError(null);
    expect(result.message).toMatch(/Couldn't reach the server/);
    expect(result.action).toBeUndefined();
  });

  it('returns network-error message when status is undefined', () => {
    const result = humanizeError(undefined);
    expect(result.message).toMatch(/Couldn't reach the server/);
  });

  it('handles 401 with sign-in action', () => {
    const result = humanizeError(401);
    expect(result.message).toMatch(/session expired/i);
    expect(result.action?.label).toBe('Sign in');
  });

  it('handles 403 with "tenant_user without tenant_id" detail', () => {
    const result = humanizeError(403, 'tenant_user without tenant_id claim');
    expect(result.message).toMatch(/account isn't fully set up/i);
    expect(result.action).toBeUndefined();
  });

  it('handles 403 with generic tenant detail', () => {
    const result = humanizeError(403, 'role tenant_user required');
    expect(result.message).toMatch(/only available to client accounts/i);
  });

  it('handles 403 without detail', () => {
    const result = humanizeError(403);
    expect(result.message).toMatch(/don't have permission/i);
  });

  it('handles 404 in page context with go-to-dashboard action', () => {
    const result = humanizeError(404, undefined, 'page');
    expect(result.message).toMatch(/couldn't find that page/i);
    expect(result.action?.label).toBe('Go to dashboard');
    expect(result.action?.href).toBe('/');
  });

  it('handles 404 in action context without dashboard CTA', () => {
    const result = humanizeError(404, undefined, 'action');
    expect(result.message).toMatch(/couldn't find what you were looking for/i);
    expect(result.action).toBeUndefined();
  });

  it('handles 409 conflict', () => {
    const result = humanizeError(409);
    expect(result.message).toMatch(/already exists/i);
  });

  it('passes through short 422 detail verbatim', () => {
    const result = humanizeError(422, 'Source domain must be lowercase');
    expect(result.message).toBe('Source domain must be lowercase');
  });

  it('hides overly long 422 detail behind generic copy', () => {
    const longDetail = 'x'.repeat(250);
    const result = humanizeError(422, longDetail);
    expect(result.message).toMatch(/check the form/i);
  });

  it('hides empty 422 detail', () => {
    const result = humanizeError(422, '');
    expect(result.message).toMatch(/check the form/i);
  });

  it('handles 500 with reload action', () => {
    const result = humanizeError(500);
    expect(result.message).toMatch(/something went wrong on our side/i);
    expect(result.action?.label).toBe('Reload page');
  });

  it('handles 502/503/504 with shared upstream message', () => {
    for (const status of [502, 503, 504]) {
      const result = humanizeError(status);
      expect(result.message).toMatch(/trouble reaching our servers/i);
      expect(result.action).toBeUndefined();
    }
  });

  it('falls back to generic message for unknown status', () => {
    const result = humanizeError(418);
    expect(result.message).toMatch(/something unexpected happened/i);
  });
});
