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
        "rounded-lg border border-border bg-canvas p-4",
        className,
      )}
    >
      <p className="text-sm text-secondary">{label}</p>
      <p className="mt-1 text-2xl font-semibold text-primary">
        {value}
      </p>
      {delta ? (
        <p className="mt-1 text-sm text-secondary">
          {delta}
        </p>
      ) : null}
    </div>
  );
}
