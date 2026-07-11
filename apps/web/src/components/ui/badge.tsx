import * as React from 'react';
import { cva, type VariantProps } from 'class-variance-authority';

import { cn } from '@/lib/cn';

const badgeVariants = cva(
  'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2',
  {
    variants: {
      variant: {
        default: 'border-transparent bg-primary text-primary-foreground shadow hover:bg-primary/80',
        secondary:
          'border-transparent bg-secondary text-secondary-foreground hover:bg-secondary/80',
        destructive:
          'border-transparent bg-destructive text-destructive-foreground shadow hover:bg-destructive/80',
        // Semantic green for terminal success states (e.g., a completed
        // migration run). Mirrors the Alert `success` variant.
        success: 'border-transparent bg-emerald-900/40 text-emerald-200',
        outline: 'border border-border text-foreground',
        // Credential-role variants — preserve Phase 1.4c color contract
        // (blue for source, amber for destination) using semantic Tailwind.
        source: 'bg-blue-900/40 text-blue-200',
        destination: 'bg-amber-900/40 text-amber-200',
        // MappingsPage mode-badge variants. Variant precedence in
        // modeBadgeVariant(): override wins over !same_domain_name; both fall
        // through to `secondary` for the pure-passthrough case.
        'mode-domain': 'border-primary/20 bg-primary/10 text-primary',
        'mode-postscript': 'border-amber-500/20 bg-amber-500/10 text-amber-300',
      },
    },
    defaultVariants: { variant: 'default' },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>, VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <div className={cn(badgeVariants({ variant }), className)} {...props} />;
}

// eslint-disable-next-line react-refresh/only-export-components
export { Badge, badgeVariants };
