/**
 * Your standing answers: the vague profile facts forms keep asking for.
 *
 * One store. The assistant records an answer you give it, the CV scan fills
 * what your CV supports, and this panel shows and edits the same facts, so
 * what you see here is what the next application will use. A value read from
 * the CV is marked "from CV" and an empty one stays empty: nothing is guessed.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { api, type StandingFact } from "@/lib/api";

export function StandingFactsPanel() {
  const facts = useQuery({
    queryKey: ["standing-facts"],
    queryFn: () => api.standingFacts(),
    staleTime: 5_000,
    refetchOnWindowFocus: true,
  });

  return (
    <section aria-labelledby="standing-facts-heading" className="mb-10">
      <h2 id="standing-facts-heading" className="text-lg font-semibold">
        Your standing answers
      </h2>
      <p className="mt-1 mb-3 text-sm text-secondary">
        Answers forms ask again and again. Edit any of them: applications use what is
        shown here.
      </p>
      {facts.isPending ? <LoadingState label="Loading your answers" /> : null}
      {facts.error ? <ErrorState error={facts.error} /> : null}
      {facts.data ? (
        <>
          <ul className="grid gap-3 sm:grid-cols-2">
            {facts.data.slots.map((fact) => (
              <li key={fact.key}>
                <FactRow fact={fact} />
              </li>
            ))}
          </ul>
          {facts.data.other.length > 0 ? (
            <>
              <h3 className="mt-6 mb-2 text-sm font-semibold">Other answers you gave</h3>
              <ul className="grid gap-3 sm:grid-cols-2">
                {facts.data.other.map((fact) => (
                  <li key={fact.key}>
                    <FactRow fact={fact} />
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function FactRow({ fact }: { fact: StandingFact }) {
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(fact.value);
  const refresh = () => client.invalidateQueries({ queryKey: ["standing-facts"] });
  const save = useMutation({
    mutationFn: (value: string) => api.putStandingFact(fact.key, value),
    onSuccess: async () => {
      setEditing(false);
      await refresh();
    },
  });
  const clear = useMutation({
    mutationFn: () => api.deleteStandingFact(fact.key),
    onSuccess: refresh,
  });
  const label = fact.label;

  return (
    <div className="rounded-lg border border-border p-3 text-sm">
      <div className="flex items-start justify-between gap-2">
        <p className="font-medium">{label}</p>
        {fact.source === "cv" ? (
          <span className="rounded bg-status-action-surface px-1.5 py-0.5 text-xs">
            from CV
          </span>
        ) : null}
      </div>
      {editing ? (
        <form
          className="mt-2 flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (draft.trim()) save.mutate(draft.trim());
          }}
        >
          <input
            aria-label={`${label} value`}
            className="min-w-0 flex-1 rounded border border-border px-2 py-1"
            value={draft}
            maxLength={300}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={fact.hint ?? ""}
          />
          <button
            type="submit"
            className="underline-offset-4 hover:underline"
            disabled={save.isPending}
          >
            Save
          </button>
          <button
            type="button"
            className="text-secondary underline-offset-4 hover:underline"
            onClick={() => setEditing(false)}
          >
            Cancel
          </button>
        </form>
      ) : (
        <div className="mt-1 flex items-center justify-between gap-2">
          <p className={fact.value ? "" : "text-secondary"}>
            {fact.value || "Not set. The assistant will ask once."}
          </p>
          <span className="flex shrink-0 gap-2">
            <button
              type="button"
              aria-label={`Edit ${label}`}
              className="underline-offset-4 hover:underline"
              onClick={() => {
                setDraft(fact.value);
                setEditing(true);
              }}
            >
              {fact.value ? "Edit" : "Add"}
            </button>
            {fact.value ? (
              <button
                type="button"
                aria-label={`Clear ${label}`}
                className="text-secondary underline-offset-4 hover:underline"
                onClick={() => clear.mutate()}
              >
                Clear
              </button>
            ) : null}
          </span>
        </div>
      )}
      {save.error ? (
        <p role="alert" className="mt-1 text-status-danger">
          Could not save.
        </p>
      ) : null}
    </div>
  );
}
