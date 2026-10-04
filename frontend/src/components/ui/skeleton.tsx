/**
 * Skeleton (shadcn/ui, re-skinned to the §37
 * tokens). `bg-muted` (a shadcn semantic)
 * becomes `bg-raised`, the project's surface
 * token: a placeholder reads as a recessed
 * surface, not as a colour. The pulse
 * animation is removed by the global
 * `prefers-reduced-motion` rule.
 */

import { cn } from "@/lib/utils";

function Skeleton({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "animate-pulse rounded-md bg-raised",
        className,
      )}
      {...props}
    />
  );
}

export { Skeleton };
