/**
 * Catch-all route — rendered when no other route matches. Outside any
 * layout (no AppShell), so owns its own minimal chrome.
 *
 * Phase 1.6b-ii-b refactor: extracted from inline JSX in App.tsx into a
 * proper component. Polished treatment: mark logo + lucide FileQuestion +
 * friendly copy + two CTAs (Go to dashboard, Go back). The "go back" uses
 * navigate(-1) which works for the common case (stale internal link); if
 * the user landed here directly from outside the app, the dashboard CTA
 * is the natural fallback.
 */
import { FileQuestion } from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';

import { Button } from '../components/ui/button';

export function NotFoundPage() {
  const navigate = useNavigate();
  return (
    <main className="text-foreground min-h-dvh">
      <div className="mx-auto flex max-w-md flex-col items-center px-6 py-24 text-center">
        <img
          src="/uponai-mark.png"
          alt="UponAI"
          width={48}
          height={48}
          className="mb-8 h-12 w-12"
        />
        <FileQuestion
          className="text-muted-foreground mb-4 h-16 w-16"
          data-testid="not-found-icon"
        />
        <h1 className="text-3xl font-bold tracking-tight">Page not found</h1>
        <p className="text-muted-foreground mt-3">
          We couldn't find the page you're looking for. It may have moved, or the link might be
          stale.
        </p>
        <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
          <Button asChild>
            <Link to="/">Go to dashboard</Link>
          </Button>
          <Button variant="outline" onClick={() => navigate(-1)}>
            Go back
          </Button>
        </div>
        <p className="text-muted-foreground mt-8 text-sm">
          Looking for help? Contact your administrator.
        </p>
      </div>
    </main>
  );
}
