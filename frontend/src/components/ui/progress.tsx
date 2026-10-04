/**
 * Progress (shadcn/ui, re-skinned to the
 * §37 tokens).
 *
 * Re-skin map (plan F1):
 *  - `bg-secondary` (track) →
 *    `bg-raised`: the track is a
 *    surface
 *  - `bg-primary` (indicator) →
 *    `bg-accent`: the fill is the
 *    active colour
 *
 * Deviations from the registry source
 * (both fixes, documented for the final
 * report):
 *  - The registry destructures `value`
 *    out of the props and never forwards
 *    it to the Radix Root, so the
 *    progressbar has no `aria-valuenow`.
 *    The value is forwarded here.
 *  - The value is clamped to
 *    `[0, max]`: Radix rejects
 *    out-of-range values (dropping
 *    `aria-valuenow`), and the registry
 *    indicator transform would overflow
 *    the track for values above `max`.
 */

import * as React from "react";
import * as ProgressPrimitive from "@radix-ui/react-progress";

import { cn } from "@/lib/utils";

const Progress = React.forwardRef<
  React.ElementRef<typeof ProgressPrimitive.Root>,
  React.ComponentPropsWithoutRef<
    typeof ProgressPrimitive.Root
  >
>(({ className, value, max = 100, ...props }, ref) => {
  const clampedValue =
    value == null
      ? undefined
      : Math.min(Math.max(value, 0), max);
  return (
    <ProgressPrimitive.Root
      ref={ref}
      value={clampedValue}
      max={max}
      className={cn(
        "relative h-4 w-full overflow-hidden rounded-full bg-raised",
        className,
      )}
      {...props}
    >
      <ProgressPrimitive.Indicator
        className="h-full w-full flex-1 bg-accent transition-all"
        style={{
          transform: `translateX(-${100 - ((clampedValue || 0) / max) * 100}%)`,
        }}
      />
    </ProgressPrimitive.Root>
  );
});
Progress.displayName =
  ProgressPrimitive.Root.displayName;

export { Progress };
