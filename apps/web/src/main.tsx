import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router-dom';

import App from './App.tsx';
import { Auth0ProviderWithConfig } from './auth/Auth0ProviderWithConfig.tsx';
import { ImpersonationProvider } from './auth/ImpersonationProvider.tsx';
import './index.css';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});

const root = document.getElementById('root');
if (!root) throw new Error('Root element #root not found');

createRoot(root).render(
  <StrictMode>
    <Auth0ProviderWithConfig>
      <ImpersonationProvider>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <App />
          </BrowserRouter>
        </QueryClientProvider>
      </ImpersonationProvider>
    </Auth0ProviderWithConfig>
  </StrictMode>,
);
