import { Auth0Provider } from '@auth0/auth0-react';
import type { ReactNode } from 'react';

const domain = import.meta.env.VITE_AUTH0_DOMAIN;
const clientId = import.meta.env.VITE_AUTH0_CLIENT_ID;
const audience = import.meta.env.VITE_AUTH0_AUDIENCE;

export function Auth0ProviderWithConfig({ children }: { children: ReactNode }) {
  if (!domain || !clientId || !audience) {
    throw new Error(
      'Missing Auth0 config. Set VITE_AUTH0_DOMAIN, VITE_AUTH0_CLIENT_ID, ' +
        'VITE_AUTH0_AUDIENCE in apps/web/.env.local',
    );
  }
  return (
    <Auth0Provider
      domain={domain}
      clientId={clientId}
      authorizationParams={{
        redirect_uri: window.location.origin,
        audience,
        scope: 'openid profile email offline_access',
      }}
      cacheLocation="memory"
      useRefreshTokens={true}
      // Enable silent-auth fallback so the SDK can recover session via the
      // Auth0 SSO cookie on initial page load. Required for hard navigation
      // to deep routes (e.g., /credentials, /mappings) to work without
      // forcing the user through the sign-in CTA on every page reload.
      // Tokens still cache in memory only — not localStorage — for XSS
      // hardening.
      useRefreshTokensFallback={true}
    >
      {children}
    </Auth0Provider>
  );
}
