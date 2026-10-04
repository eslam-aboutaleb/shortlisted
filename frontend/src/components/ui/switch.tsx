/**
 * Switch (shadcn/ui, re-skinned to the §37
 * tokens).
 *
 * Re-skin map (plan F1):
 *  - `data-[state=checked]:bg-primary` →
 *    `data-[state=checked]:bg-accent`
 *  - `data-[state=unchecked]:bg-input` is
 *    already a project token and stays.
 *  - `border-transparent` → `border-border-strong`:
 *    in this palette `--input-background` and
 *    `--background` are the same white, so an
 *    unchecked track is invisible without a
 *    border; the stronger border token carries
 *    the affordance.
 *  - `bg-background` (thumb) → `bg-canvas`;
 *    `shadow-lg` → `shadow-md` (the project
 *    declares two shadow levels, both
 *    subtle); `ring-0` → removed (a no-op
 *    once no ring utility exists).
 *  - `ring-*` / `focus-visible:ring-*` →
 *    removed: the global `:focus-visible`
 *    outline in `globals.css` is the single
 *    focus treatment.
 *  - The `"use client"` directive is an RSC
 *    artifact; this is a Vite SPA
 *    (`rsc: false`), so it is removed.
 */

import * as React from "react";
import * as SwitchPrimitives from "@radix-ui/react-switch";

import { cn } from "@/lib/utils";

const Switch = React.forwardRef<
  React.ElementRef<typeof SwitchPrimitives.Root>,
  React.ComponentPropsWithoutRef<
    typeof SwitchPrimitives.Root
  >
>(({ className, ...props }, ref) => (
  <SwitchPrimitives.Root
    className={cn(
      "peer inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border-2 border-border-strong transition-colors disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:bg-accent data-[state=unchecked]:bg-input",
      className,
    )}
    {...props}
    ref={ref}
  >
    <SwitchPrimitives.Thumb
      className={cn(
        "pointer-events-none block h-5 w-5 rounded-full bg-canvas shadow-md transition-transform data-[state=checked]:translate-x-5 data-[state=unchecked]:translate-x-0",
      )}
    />
  </SwitchPrimitives.Root>
));
Switch.displayName = SwitchPrimitives.Root.displayName;

export { Switch };
