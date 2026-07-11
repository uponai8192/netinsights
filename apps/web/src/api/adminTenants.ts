/**
 * Typed client for the Phase 1.7.1 admin-only tenant directory.
 *
 * Backed by GET /api/admin/tenants — returns only active + non-deleted
 * tenants (the ones an admin can actually impersonate). Used by the
 * AdminTenantsPage selector; the impersonation flow itself doesn't read
 * this — it stores tenant_name/slug from the selector click into
 * sessionStorage for the banner.
 */

import { makeRequest, type TokenGetter } from './http';

export interface AdminTenantRow {
  id: string;
  name: string;
  slug: string;
  status: string;
  created_at: string;
}

export class AdminTenantsApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.name = 'AdminTenantsApiError';
    this.status = status;
    this.detail = detail;
  }
}

const request = makeRequest(AdminTenantsApiError);

export async function listAdminTenants(getToken: TokenGetter): Promise<AdminTenantRow[]> {
  return request<AdminTenantRow[]>(getToken, '/api/admin/tenants');
}
