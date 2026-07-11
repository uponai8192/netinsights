/**
 * Form-error alert. Wraps shadcn Alert + humanizeError() into a single
 * component used at the bottom of forms (or anywhere a server error needs
 * to surface). Replaces the hand-rolled red <div> blocks that previously
 * lived in each form page.
 *
 * Audience reframe: this component centralizes the humanization so no
 * form ever again renders raw `${status}: ${detail}` to the user.
 *
 * Action-button behavior:
 *   - If humanizeError returns an action with `href`: render as a router
 *     Link inside an outline button (navigation).
 *   - If humanizeError returns an action without `href`: render as a
 *     button that calls the caller's onRetry. If onRetry is omitted,
 *     the action button is suppressed entirely (better than a dead button).
 *   - If humanizeError returns no action: just the message.
 */
import { AlertCircle } from 'lucide-react';
import { Link } from 'react-router-dom';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { humanizeError } from '@/lib/humanizeError';

interface FormErrorProps {
  status: number | null | undefined;
  detail?: string;
  onRetry?: () => void;
  title?: string;
}

export function FormError({ status, detail, onRetry, title }: FormErrorProps) {
  if (status == null && (!detail || detail.length === 0)) return null;

  const { message, action } = humanizeError(status, detail, 'form');
  const showActionButton = action ? Boolean(action.href) || Boolean(onRetry) : false;

  return (
    <Alert variant="destructive">
      <AlertCircle className="h-4 w-4" />
      {title && <AlertTitle>{title}</AlertTitle>}
      <AlertDescription className="flex items-start justify-between gap-3">
        <span className="flex-1">{message}</span>
        {showActionButton &&
          action &&
          (action.href ? (
            // Unreachable in production with the current humanizeError taxonomy:
            // 'form' context never returns an href today (only 'page'-context
            // 404s do). Kept for future taxonomy extensions where form-context
            // 401 / 500 might gain href-style navigation targets.
            <Button asChild variant="outline" size="sm">
              <Link to={action.href}>{action.label}</Link>
            </Button>
          ) : (
            <Button variant="outline" size="sm" onClick={onRetry}>
              {action.label}
            </Button>
          ))}
      </AlertDescription>
    </Alert>
  );
}
