/**
 * Dismissable callout for the top of forms. Explains the form's purpose with
 * a concrete worked example. Dismissal is per-callout via localStorage so
 * users who already know the form don't keep seeing the explanation.
 *
 * Graceful degrade: if localStorage is unavailable (private mode, quota),
 * the callout still renders and dismisses for the current session only.
 */
import { Lightbulb, X } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';

import { Card, CardContent } from '@/components/ui/card';
import { cn } from '@/lib/cn';

interface FormCalloutProps {
  title: string;
  children: ReactNode;
  storageKey: string;
  icon?: ReactNode;
}

function readDismissed(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === 'true';
  } catch {
    return false;
  }
}

function writeDismissed(key: string): void {
  try {
    window.localStorage.setItem(key, 'true');
  } catch {
    // private mode / quota — degrade to session-only state
  }
}

export function FormCallout({ title, children, storageKey, icon }: FormCalloutProps) {
  const [hidden, setHidden] = useState(() => readDismissed(storageKey));
  const [animating, setAnimating] = useState(false);

  useEffect(() => {
    if (!animating) return;
    const t = setTimeout(() => setHidden(true), 200);
    return () => clearTimeout(t);
  }, [animating]);

  if (hidden) return null;

  const labelId = `callout-${storageKey}`;

  return (
    <section
      role="region"
      aria-labelledby={labelId}
      className={cn('transition-all duration-200', animating && 'pointer-events-none opacity-0')}
    >
      <Card className="border-primary/30 bg-card-muted border-l-4">
        <CardContent className="flex gap-3 p-4">
          <div className="text-primary mt-0.5 shrink-0">
            {icon ?? <Lightbulb className="h-5 w-5" />}
          </div>
          <div className="flex-1">
            <p id={labelId} className="font-semibold">
              {title}
            </p>
            <div className="text-muted-foreground mt-1 text-sm">{children}</div>
          </div>
          <button
            type="button"
            aria-label="Dismiss this help message"
            onClick={() => {
              writeDismissed(storageKey);
              setAnimating(true);
            }}
            className="text-muted-foreground hover:text-foreground -mt-1 -mr-1 shrink-0 rounded-md p-1 transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </CardContent>
      </Card>
    </section>
  );
}
