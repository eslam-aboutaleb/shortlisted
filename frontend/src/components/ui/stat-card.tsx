/**
 * Stat card (plan F1, Task 4).
 *
 * A single metric: a label, a value and an optional
 * delta. The card is icon-free by design — a metric is
 * a number, not a glyph — so there is no icon prop.
 */

import { cn } from "@/lib/utils";

export function StatCard({
  label,
  value,
  delta,
  className,
}: {
  label: string;
  value: string;
  delta?: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "rounded-lg border border-border-subtle bg-raised p-5 shadow-sm",
        className,
      )}
    >
      <p className="text-sm font-medium text-secondary">{label}</p>
      <p className="mt-2 text-3xl font-semibold tracking-tight text-primary">{value}</p>
      {delta ? <p className="mt-2 text-sm text-muted-safe">{delta}</p> : null}
    </div>
  );
}
