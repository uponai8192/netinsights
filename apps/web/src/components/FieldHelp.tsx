/**
 * Small "?" icon next to a form label that opens a popover with explanation
 * text on click. Opt-in field-level help — discoverable but not forced.
 *
 * Per the audience-reframe principle: users who know NetSapiens skip the
 * help; users who don't can self-orient without the form imposing a tour.
 *
 * Popover is click-triggered (touch-friendly) and Escape-dismissable
 * (handled natively by Radix Popover).
 */
import { HelpCircle } from 'lucide-react';
import type { ReactNode } from 'react';

import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';

interface FieldHelpProps {
  children: ReactNode;
  label?: string;
  side?: 'top' | 'right' | 'bottom' | 'left';
}

export function FieldHelp({ children, label = 'More information', side = 'top' }: FieldHelpProps) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={label}
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex h-5 w-5 items-center justify-center rounded-full transition-colors focus-visible:ring-1 focus-visible:outline-none"
        >
          <HelpCircle className="h-4 w-4" />
        </button>
      </PopoverTrigger>
      <PopoverContent side={side} className="max-w-xs text-sm leading-relaxed">
        {children}
      </PopoverContent>
    </Popover>
  );
}
