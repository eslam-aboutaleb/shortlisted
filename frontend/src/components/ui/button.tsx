/**
 * Button (shadcn/ui, re-skinned to the §37 tokens).
 *
 * Re-skin map (plan F1):
 *  - `bg-primary text-primary-foreground` →
 *    `bg-accent text-accent-text`
 *  - `hover:bg-primary/90` → `hover:bg-accent-hover`
 *  - `bg-secondary text-secondary-foreground` →
 *    `bg-raised text-primary`
 *  - `bg-accent text-accent-foreground` →
 *    `bg-accent-subtle text-primary`
 *  - `bg-destructive text-destructive-foreground` →
 *    `bg-status-danger-surface text-status-danger`
 *  - `ring-*` / `focus-visible:ring-*` → removed:
 *    the global `:focus-visible` outline in
 *    `globals.css` is the single focus treatment.
 */

import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md text-sm font-medium transition-colors disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default: "bg-accent text-accent-text shadow-sm hover:bg-accent-hover",
        destructive:
          "bg-status-danger-surface text-status-danger hover:bg-status-danger-surface/90",
        outline:
          "border border-input bg-canvas shadow-sm hover:bg-accent-subtle hover:text-primary",
        secondary: "bg-raised text-primary hover:bg-surface-hover",
        ghost: "hover:bg-accent-subtle hover:text-primary",
        link: "text-accent underline-offset-4 hover:underline",
      },
      size: {
        default: "h-11 px-4 py-2",
        sm: "h-9 rounded-md px-3",
        lg: "h-12 rounded-md px-8",
        icon: "h-11 w-11",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends
    React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";

export { Button, buttonVariants };
