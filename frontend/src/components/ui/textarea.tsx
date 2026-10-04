/**
 * Textarea (shadcn/ui, re-skinned to the §37
 * tokens). Re-skin map: see `input.tsx` — the
 * same surface, placeholder and focus rules
 * apply. `min-h-[80px]` becomes `min-h-20`,
 * which is the same height expressed through
 * the spacing scale.
 */

import * as React from "react";

import { cn } from "@/lib/utils";

const Textarea = React.forwardRef<HTMLTextAreaElement, React.ComponentProps<"textarea">>(
  ({ className, ...props }, ref) => {
    return (
      <textarea
        className={cn(
          "flex min-h-20 w-full rounded-md border border-input bg-input px-3 py-2 text-base file:text-primary placeholder:text-muted-safe disabled:cursor-not-allowed disabled:opacity-50 md:text-sm",
          className,
        )}
        ref={ref}
        {...props}
      />
    );
  },
);
Textarea.displayName = "Textarea";

export { Textarea };
