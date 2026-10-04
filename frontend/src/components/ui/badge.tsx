/**
 * Badge (shadcn/ui, re-skinned to the §37
 * tokens).
 *
 * Re-skin map (plan F1):
 *  - `bg-primary text-primary-foreground` →
 *    `bg-accent text-accent-text`
 *  - `hover:bg-primary/80` →
 *    `hover:bg-accent-hover`
 *  - `bg-secondary text-secondary-foreground` →
 *    `bg-raised text-primary`
 *  - `bg-destructive text-destructive-foreground` →
 *    `bg-status-danger-surface text-status-danger`
 *  - `text-foreground` (outline) → `text-primary`
 *  - `focus:ring-*` → removed: the global
 *    `:focus-visible` outline is the single
 *    focus treatment.
 */

import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors",
  {
    variants: {
      variant: {
        default:
          "border-transparent bg-accent text-accent-text hover:bg-accent-hover",
        secondary:
          "border-transparent bg-raised text-primary hover:bg-surface-hover",
        destructive:
          "border-transparent bg-status-danger-surface text-status-danger hover:bg-status-danger-surface/90",
        outline: "border-border text-primary",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return (
    <div
      className={cn(badgeVariants({ variant }), className)}
      {...props}
    />
  );
}

export { Badge, badgeVariants };
