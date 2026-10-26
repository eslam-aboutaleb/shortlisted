import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export function LlmBudgetPanel() {
  const budget = useQuery({
    queryKey: ["llm-budget"],
    queryFn: api.getLlmBudget,
    retry: false,
  });
  return (
    <section aria-label="Model spending" className="rounded-lg border border-border p-4">
      <h2 className="font-semibold">Model spending</h2>
      {budget.isError ? (
        <p>
          Usage is unavailable. Paid model operations require a working budget ledger.
        </p>
      ) : budget.data ? (
        <>
          <p className="mt-2 text-sm">
            Spent: {budget.data.spent} {budget.data.currency} · Reserved:{" "}
            {budget.data.reserved} {budget.data.currency} · Daily limit:{" "}
            {budget.data.daily_limit} {budget.data.currency}
          </p>
          <p className="text-sm text-secondary">
            Next daily reset: {new Date(budget.data.next_reset).toLocaleString()}
          </p>
          {budget.data.unknown_charges > 0 ? (
            <p role="status">
              Provider usage is uncertain for {budget.data.unknown_charges} attempts.
              Their reservations remain held pending reconciliation.
            </p>
          ) : null}
          {budget.data.denials.length ? (
            <p role="status">
              Blocked model operations: {budget.data.denials.join(", ")}
            </p>
          ) : null}
        </>
      ) : (
        <p>Loading model usage…</p>
      )}
    </section>
  );
}
