import { useAuth0 } from '@auth0/auth0-react';

const namespace = import.meta.env.VITE_AUTH0_NAMESPACE;

export function useAuth() {
  const { user, isAuthenticated, isLoading, loginWithRedirect, logout, getAccessTokenSilently } =
    useAuth0();

  const rolesClaim = user?.[`${namespace}/roles`];
  const roles: string[] = Array.isArray(rolesClaim) ? rolesClaim : [];
  const tenantId = (user?.[`${namespace}/tenant_id`] as string | undefined) ?? null;

  return {
    user,
    isAuthenticated,
    isLoading,
    roles,
    tenantId,
    login: () => loginWithRedirect(),
    logout: () => logout({ logoutParams: { returnTo: window.location.origin } }),
    getAccessTokenSilently,
  };
}
