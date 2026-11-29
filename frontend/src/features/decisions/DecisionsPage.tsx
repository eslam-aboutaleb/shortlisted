import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { api, type DecisionKind, type UserDecision } from "@/lib/api";

const KIND_LABELS: Record<DecisionKind, string> = {
  approve: "Approved postings",
  skip: "Skipped postings",
  exclude_company: "Excluded companies",
};
const KINDS: DecisionKind[] = ["exclude_company", "skip", "approve"];

/**
 * What the user already decided. The agent reads the same list through
 * `get_user_decisions`, so a company excluded here is left out of searches
 * and a skipped posting is not offered again.
 */
export function DecisionsPage() {
  const client = useQueryClient();
  const decisions = useQuery({ queryKey: ["decisions"], queryFn: api.decisions });
  const [company, setCompany] = useState("");
  const [reason, setReason] = useState("");

  const refresh = () => client.invalidateQueries({ queryKey: ["decisions"] });
  const exclude = useMutation({
    mutationFn: () =>
      api.recordDecision("exclude_company", company.trim(), reason.trim()),
    onSuccess: async () => {
      setCompany("");
      setReason("");
      await refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (decision: UserDecision) =>
      api.removeDecision(decision.kind, decision.subject),
    onSuccess: refresh,
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (company.trim()) exclude.mutate();
  };

  if (decisions.isPending) return <LoadingState label="Loading decisions" />;
  if (decisions.isError) return <ErrorState error={decisions.error} />;

  const rows = decisions.data;
  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Decisions</h1>
        <p className="mt-1 text-sm text-secondary">
          Companies and postings you already settled. Searches leave excluded companies
          out, and your agent reads this list before offering a posting again.
        </p>
      </header>

      <form
        onSubmit={submit}
        aria-label="Exclude a company"
        className="flex flex-wrap items-end gap-3 rounded-lg border border-border-subtle p-4"
      >
        <label className="text-sm">
          <span className="block font-medium">Company</span>
          <input
            className="mt-1 rounded-md border border-border px-3 py-2"
            value={company}
            onChange={(e) => setCompany(e.target.value)}
          />
        </label>
        <label className="text-sm">
          <span className="block font-medium">Reason (optional)</span>
          <input
            className="mt-1 rounded-md border border-border px-3 py-2"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
        <button
          type="submit"
          disabled={!company.trim() || exclude.isPending}
          className="rounded-md border border-border px-3 py-2 text-sm font-medium"
        >
          Exclude company
        </button>
        {exclude.isError ? <ErrorState error={exclude.error} /> : null}
      </form>

      {rows.length === 0 ? (
        <EmptyState
          title="No decisions yet"
          description="When you skip a posting or exclude a company, it shows up here."
        />
      ) : (
        KINDS.map((kind) => {
          const group = rows.filter((row) => row.kind === kind);
          if (group.length === 0) return null;
          return (
            <section key={kind} aria-label={KIND_LABELS[kind]}>
              <h2 className="font-semibold">{KIND_LABELS[kind]}</h2>
              <ul className="mt-2 space-y-2">
                {group.map((row) => (
                  <li
                    key={`${row.kind}:${row.subject}`}
                    className="flex flex-wrap items-center justify-between gap-3"
                  >
                    <span>
                      {row.subject}
                      {row.reason ? (
                        <span className="text-secondary"> · {row.reason}</span>
                      ) : null}
                    </span>
                    <button
                      className="rounded-md border border-border px-3 py-1 text-sm"
                      disabled={remove.isPending}
                      onClick={() => remove.mutate(row)}
                      aria-label={`Undo ${row.subject}`}
                    >
                      Undo
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          );
        })
      )}
      {remove.isError ? <ErrorState error={remove.error} /> : null}
    </div>
  );
}
