/**
 * Input (shadcn/ui, re-skinned to the §37 tokens).
 *
 * Re-skin map (plan F1):
 *  - `bg-background` → `bg-input` (the input
 *    surface token, `--input-background`)
 *  - `file:text-foreground` → `file:text-primary`
 *  - `placeholder:text-muted-foreground` →
 *    `placeholder:text-muted-safe` (small text
 *    must clear WCAG AA)
 *  - `ring-*` / `focus-visible:ring-*` →
 *    removed: the global `:focus-visible`
 *    outline in `globals.css` is the single
 *    focus treatment.
 */

import * as React from "react";

import { cn } from "@/lib/utils";

const Input = React.forwardRef<HTMLInputElement, React.ComponentProps<"input">>(
  ({ className, type, ...props }, ref) => {
    return (
      <input
        type={type}
        className={cn(
          "flex h-11 w-full rounded-lg border border-input bg-input px-3 py-2 text-base file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-primary transition-colors placeholder:text-muted-safe hover:border-border-strong disabled:cursor-not-allowed disabled:opacity-50 md:text-sm",
          className,
        )}
        ref={ref}
        {...props}
      />
    );
  },
);
Input.displayName = "Input";

export { Input };
