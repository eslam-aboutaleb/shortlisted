/**
 * RadioGroup (shadcn/ui, re-skinned to the
 * §37 tokens).
 *
 * Re-skin map (plan F1):
 *  - `border-primary` → `border-border-strong`
 *  - `text-primary` (the indicator dot's
 *    `fill-current` colour) → `text-accent`:
 *    shadcn's "primary" colour is the
 *    project's accent
 *  - `ring-*` / `focus:ring-*` /
 *    `focus-visible:ring-*` → removed: the
 *    global `:focus-visible` outline in
 *    `globals.css` is the single focus
 *    treatment.
 *  - The registry's `lucide-react` circle
 *    glyph is inline SVG (see `icons.tsx`).
 */

import * as React from "react";
import * as RadioGroupPrimitive from "@radix-ui/react-radio-group";

import { cn } from "@/lib/utils";

import { Circle } from "./icons";

const RadioGroup = React.forwardRef<
  React.ElementRef<typeof RadioGroupPrimitive.Root>,
  React.ComponentPropsWithoutRef<
    typeof RadioGroupPrimitive.Root
  >
>(({ className, ...props }, ref) => {
  return (
    <RadioGroupPrimitive.Root
      className={cn("grid gap-2", className)}
      {...props}
      ref={ref}
    />
  );
});
RadioGroup.displayName =
  RadioGroupPrimitive.Root.displayName;

const RadioGroupItem = React.forwardRef<
  React.ElementRef<typeof RadioGroupPrimitive.Item>,
  React.ComponentPropsWithoutRef<
    typeof RadioGroupPrimitive.Item
  >
>(({ className, ...props }, ref) => {
  return (
    <RadioGroupPrimitive.Item
      ref={ref}
      className={cn(
        "aspect-square h-4 w-4 rounded-full border border-border-strong text-accent disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    >
      <RadioGroupPrimitive.Indicator className="flex items-center justify-center">
        <Circle className="h-2.5 w-2.5 fill-current text-current" />
      </RadioGroupPrimitive.Indicator>
    </RadioGroupPrimitive.Item>
  );
});
RadioGroupItem.displayName =
  RadioGroupPrimitive.Item.displayName;

export { RadioGroup, RadioGroupItem };
