/**
 * Checkbox (shadcn/ui, re-skinned to the §37
 * tokens).
 *
 * Re-skin map (plan F1):
 *  - `border-primary` → `border-border-strong`
 *    (the stronger border token, for a
 *    control edge)
 *  - `data-[state=checked]:bg-primary` →
 *    `data-[state=checked]:bg-accent`
 *  - `data-[state=checked]:text-primary-foreground`
 *    → `data-[state=checked]:text-accent-text`
 *  - `ring-*` / `focus-visible:ring-*` →
 *    removed: the global `:focus-visible`
 *    outline in `globals.css` is the single
 *    focus treatment.
 *  - The `"use client"` directive is an RSC
 *    artifact; this is a Vite SPA
 *    (`rsc: false`), so it is removed.
 *  - The registry's `lucide-react` check
 *    glyph is inline SVG (see `icons.tsx`).
 */

import * as React from "react";
import * as CheckboxPrimitive from "@radix-ui/react-checkbox";

import { cn } from "@/lib/utils";

import { Check } from "./icons";

const Checkbox = React.forwardRef<
  React.ElementRef<typeof CheckboxPrimitive.Root>,
  React.ComponentPropsWithoutRef<
    typeof CheckboxPrimitive.Root
  >
>(({ className, ...props }, ref) => (
  <CheckboxPrimitive.Root
    ref={ref}
    className={cn(
      "grid place-content-center peer h-4 w-4 shrink-0 rounded-sm border border-border-strong disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:bg-accent data-[state=checked]:text-accent-text",
      className,
    )}
    {...props}
  >
    <CheckboxPrimitive.Indicator
      className={cn("grid place-content-center text-current")}
    >
      <Check className="h-4 w-4" />
    </CheckboxPrimitive.Indicator>
  </CheckboxPrimitive.Root>
));
Checkbox.displayName =
  CheckboxPrimitive.Root.displayName;

export { Checkbox };
