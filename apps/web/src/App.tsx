import { Outlet, Route, Routes } from 'react-router-dom';

import { RequireAdmin } from './auth/RequireAdmin';
import { RequireAuth } from './auth/RequireAuth';
import { RequireTenantUser } from './auth/RequireTenantUser';
import { AppShell } from './components/AppShell';
import { AddCredentialsPage } from './pages/AddCredentialsPage';
import { AdminTenantsPage } from './pages/AdminTenantsPage';
import { AutoAttendantsPage } from './pages/AutoAttendantsPage';
import { CallHistoryPage } from './pages/CallHistoryPage';
import { CallQueuesPage } from './pages/CallQueuesPage';
import { CredentialsPage } from './pages/CredentialsPage';
import { EditCredentialPage } from './pages/EditCredentialPage';
import { EditCredentialPortalAuthPage } from './pages/EditCredentialPortalAuthPage';
import { HomePage } from './pages/HomePage';
import { InvitePage } from './pages/InvitePage';
import { MappingFormPage } from './pages/MappingFormPage';
import { MappingRunsPage } from './pages/MappingRunsPage';
import { MappingsPage } from './pages/MappingsPage';
import { MigrationRunDetailPage } from './pages/MigrationRunDetailPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { SettingsPage } from './pages/SettingsPage';
import { SignupPage } from './pages/SignupPage';
import { SourceDomainsPage } from './pages/SourceDomainsPage';
import { UsersPage } from './pages/UsersPage';

function AuthenticatedLayout() {
  return (
    <RequireAuth>
      <AppShell>
        <Outlet />
      </AppShell>
    </RequireAuth>
  );
}

function TenantLayout() {
  return (
    <RequireTenantUser>
      <Outlet />
    </RequireTenantUser>
  );
}

function AdminLayout() {
  return (
    <RequireAuth>
      <RequireAdmin>
        <AppShell>
          <Outlet />
        </AppShell>
      </RequireAdmin>
    </RequireAuth>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<HomePage />} />
      <Route path="/signup" element={<SignupPage />} />
      <Route element={<AuthenticatedLayout />}>
        <Route element={<TenantLayout />}>
          <Route path="/credentials" element={<CredentialsPage />} />
          <Route path="/credentials/new" element={<AddCredentialsPage />} />
          <Route path="/credentials/:id/edit" element={<EditCredentialPage />} />
          <Route path="/credentials/:id/portal-auth" element={<EditCredentialPortalAuthPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/mappings" element={<MappingsPage />} />
          <Route path="/mappings/new" element={<MappingFormPage />} />
          <Route path="/mappings/:id/edit" element={<MappingFormPage />} />
          <Route path="/mappings/:id/runs" element={<MappingRunsPage />} />
          <Route path="/migration-runs/:runId" element={<MigrationRunDetailPage />} />
          <Route path="/source-domains" element={<SourceDomainsPage />} />
          <Route path="/users" element={<UsersPage />} />
          <Route path="/call-queues" element={<CallQueuesPage />} />
          <Route path="/auto-attendants" element={<AutoAttendantsPage />} />
          <Route path="/call-history" element={<CallHistoryPage />} />
        </Route>
      </Route>
      <Route element={<AdminLayout />}>
        <Route path="/admin/tenants" element={<AdminTenantsPage />} />
        <Route path="/admin/invite" element={<InvitePage />} />
      </Route>
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
