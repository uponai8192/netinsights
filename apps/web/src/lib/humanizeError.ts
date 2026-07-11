/**
 * Per-error-class taxonomy for user-facing error rendering.
 *
 * Returns friendly copy + an optional suggested action. The `context`
 * argument signals where the error appears (page navigation vs. inline
 * form validation vs. an action result), which slightly changes copy
 * (e.g. a 404 on page-load gets a "Go to dashboard" CTA; a 404 from a
 * resource fetch doesn't).
 *
 * The taxonomy lives here; integrations into existing pages happen in
 * Phase 1.6b. For 1.6a, only the new HomePage / AppShell error paths
 * consume this utility.
 *
 * Audience reframe (PRODUCT_SPEC.md): users may be IT-adjacent or
 * non-technical small-business owners. All copy avoids NetSapiens
 * jargon and HTTP status numbers.
 */

export type ErrorContext = 'page' | 'form' | 'action';

export interface HumanizedErrorAction {
  label: string;
  href?: string;
}

export interface HumanizedError {
  message: string;
  action?: HumanizedErrorAction;
}

export function humanizeError(
  status: number | null | undefined,
  detail?: string,
  context: ErrorContext = 'action',
): HumanizedError {
  if (status == null) {
    return {
      message: "Couldn't reach the server. Check your internet connection and try again.",
    };
  }

  switch (status) {
    case 401:
      return {
        message: 'Your session expired. Please sign in again.',
        action: { label: 'Sign in' },
      };

    case 403: {
      if (detail && detail.includes('tenant_user without tenant_id')) {
        return {
          message: "Your account isn't fully set up yet. Contact your administrator for help.",
        };
      }
      if (detail && detail.toLowerCase().includes('tenant')) {
        return { message: 'This page is only available to client accounts.' };
      }
      return { message: "You don't have permission to access this." };
    }

    case 404:
      return context === 'page'
        ? {
            message: "We couldn't find that page. It may have moved or been deleted.",
            action: { label: 'Go to dashboard', href: '/' },
          }
        : { message: "We couldn't find what you were looking for." };

    case 409:
      return { message: 'That already exists. Edit the existing one, or use a different name.' };

    case 422:
      if (detail && detail.length > 0 && detail.length < 200) {
        return { message: detail };
      }
      return { message: 'Please check the form and try again.' };

    case 500:
      return {
        message: 'Something went wrong on our side. Please try again in a moment.',
        action: { label: 'Reload page' },
      };

    case 502:
    case 503:
    case 504:
      return {
        message: "We're having trouble reaching our servers. Please try again shortly.",
      };

    default:
      return { message: 'Something unexpected happened. Please try again.' };
  }
}
