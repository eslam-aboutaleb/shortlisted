/**
 * Answer Bank (spec §32).
 *
 * Reusable answers to the questions ATS forms keep asking. Two
 * rules are structural here rather than cosmetic: the categories
 * are the ones a form actually asks about (work authorization,
 * sponsorship, relocation, remote, salary), and nothing becomes
 * reusable without the candidate saying so - an answer that
 * merely appeared in one application stays out of the bank.
 *
 * The second surface on this page is the triage queue (plan 27):
 * the questions an application asked that no answer covered.
 * They are the failure log as a to-do list, and the answer the
 * candidate writes for one goes through the same gates as every
 * other banked answer - so a question the bank cannot serve, an
 * EEO question above all, is refused with the reason and stays
 * in the queue rather than vanishing.
 *
 * The bank's own list is served by the real router; a 501 is
 * still rendered honestly, because a deployment running an API
 * without it cannot have an answer bank, and "you have no saved
 * answers" would read as a fact about the candidate rather than
 * about the feature.
 */

import { useMemo, useState } from "react";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiProblem, api, type BankedAnswer, type TriageEntry } from "@/lib/api";

import { ReadinessNotice } from "@/features/shared/ReadinessNotice";

const RESOURCE_STALE_MS = 30_000;

/**
 * The categories the bank groups by, in the order a form asks
 * them. A category the API returns that is not in this list is
 * still shown, under its own name, rather than dropped.
 */
const CATEGORY_ORDER = [
  "work_authorization",
  "sponsorship",
  "relocation",
  "remote",
  "salary",
] as const;

const CATEGORY_LABELS: Record<string, string> = {
  work_authorization: "Work authorization",
  sponsorship: "Visa sponsorship",
  relocation: "Relocation",
  remote: "Remote work",
  salary: "Salary",
};

export function categoryLabel(category: string): string {
  return CATEGORY_LABELS[category] ?? formatToken(category);
}

function formatToken(value: string): string {
  return value
    .split("_")
    .filter((word) => word.length > 0)
    .map((word, index) =>
      index === 0
        ? word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
        : word.toLowerCase(),
    )
    .join(" ");
}

export function useAnswerBank() {
  return useQuery({
    queryKey: ["answer-bank"],
    queryFn: () => api.getAnswerBank(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/**
 * The questions an application asked and no answer covered.
 *
 * Its own query key, because the two lists answer different
 * questions and change at different times: banking one entry has
 * to invalidate both, and a candidate watching the queue shrink
 * should not have to re-read the bank to see it happen.
 */
export function useAnswerBankTriage() {
  return useQuery({
    queryKey: ["answer-bank-triage"],
    queryFn: () => api.getAnswerBankTriage(),
    staleTime: RESOURCE_STALE_MS,
  });
}

export function AnswerBankPage() {
  const bank = useAnswerBank();
  const triage = useAnswerBankTriage();

  const grouped = useMemo(() => {
    const answers = bank.data?.answers ?? [];
    const byCategory = new Map<string, BankedAnswer[]>();
    for (const answer of answers) {
      const bucket = byCategory.get(answer.category) ?? [];
      bucket.push(answer);
      byCategory.set(answer.category, bucket);
    }
    const known = CATEGORY_ORDER.filter((category) => byCategory.has(category));
    const other = [...byCategory.keys()]
      .filter((category) => !CATEGORY_ORDER.includes(category as never))
      .sort();
    return [...known, ...other].map((category) => ({
      category,
      answers: byCategory.get(category) ?? [],
    }));
  }, [bank.data]);

  const entries = triage.data?.entries ?? [];

  return (
    <>
      <PageHeader
        title="Answer Bank"
        description="Answers to the questions every form asks, kept only once you have approved them."
      />
      <ReadinessNotice />
      {bank.isPending ? <LoadingState label="Loading the answer bank" /> : null}
      {bank.error ? <ErrorState error={bank.error} /> : null}

      {/*
        An unimplemented endpoint is two facts, not one: the bank
        cannot be read, and it therefore holds nothing. Both are
        stated, because "you have no saved answers" on its own
        would read as a fact about the candidate rather than about
        the feature.
      */}
      {bank.error instanceof ApiProblem && bank.error.isNotImplemented ? (
        <EmptyState
          title="No saved answers yet"
          description="The API declares this endpoint but does not implement it yet, so the bank cannot be read. Once it does, an answer is saved only after you approve it, so nothing reaches a form on your behalf."
        />
      ) : null}

      {bank.data && grouped.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border p-8 text-center text-sm text-secondary">
          No saved answers yet. An answer is saved only after you approve it, so nothing
          reaches a form on your behalf.
        </p>
      ) : null}

      {grouped.map((group) => (
        <section
          key={group.category}
          aria-label={categoryLabel(group.category)}
          className="mb-6 rounded-lg border border-border-subtle p-4"
        >
          <h2 className="text-sm font-semibold">{categoryLabel(group.category)}</h2>
          <ul className="mt-3 space-y-4">
            {group.answers.map((answer) => (
              <BankedAnswerRow key={answer.id} answer={answer} />
            ))}
          </ul>
        </section>
      ))}

      {/*
        The triage queue comes last because it is the work the bank
        has not done yet, and a candidate opening the page is here
        for the answers they already have. A 501 there is not an
        error worth showing: a deployment without the queue simply
        has no failure log, which is the same as none to triage.
      */}
      {triage.isPending ? <LoadingState label="Loading unanswered questions" /> : null}
      {triage.error && !isNotImplemented(triage.error) ? (
        <ErrorState error={triage.error} />
      ) : null}
      {triage.data ? (
        <section
          aria-label="Unanswered questions"
          className="mb-6 rounded-lg border border-border-subtle p-4"
        >
          <h2 className="text-sm font-semibold">Unanswered questions</h2>
          <p className="mt-1 text-sm text-secondary">
            A form asked these and no answer covered them. Writing an answer here banks it
            for next time, under the same approval rules as every other answer.
          </p>
          {entries.length === 0 ? (
            <p className="mt-3 text-sm text-secondary">
              No unanswered questions right now.
            </p>
          ) : (
            <ul className="mt-3 space-y-4">
              {entries.map((entry) => (
                <TriageRow key={entry.id} entry={entry} />
              ))}
            </ul>
          )}
        </section>
      ) : null}
    </>
  );
}

function TriageRow({ entry }: { entry: TriageEntry }) {
  const client = useQueryClient();
  const [banking, setBanking] = useState(false);
  const [value, setValue] = useState("");

  const bank = useMutation({
    mutationFn: () => api.bankTriageEntry(entry.id, { answer: value.trim() }),
    onSuccess: () => {
      // Both lists change: the entry leaves the queue and the answer
      // arrives in the bank, and neither is this row's to guess at.
      void client.invalidateQueries({ queryKey: ["answer-bank-triage"] });
      void client.invalidateQueries({ queryKey: ["answer-bank"] });
      setBanking(false);
      setValue("");
    },
  });

  return (
    <li className="border-b border-border-subtle pb-4 last:border-b-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-medium">{entry.question}</p>
        <StatusBadge status="action">{categoryLabel(entry.category)}</StatusBadge>
      </div>
      <p className="mt-1 text-xs text-secondary">
        Asked as a {formatToken(entry.field_type)} field.
      </p>

      {banking ? (
        <>
          <label
            htmlFor={`triage-${entry.id}`}
            className="mt-2 block text-sm font-medium"
          >
            Your answer
          </label>
          <textarea
            id={`triage-${entry.id}`}
            value={value}
            rows={3}
            onChange={(event) => setValue(event.target.value)}
            placeholder="Write the answer you would give a form that asked this."
            className="mt-1 w-full rounded-md border border-input bg-input px-3 py-2 text-sm"
          />
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              onClick={() => void bank.mutate()}
              disabled={bank.isPending || value.trim().length === 0}
              className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
            >
              {bank.isPending ? "Saving" : "Save to the bank"}
            </button>
            <button
              type="button"
              onClick={() => {
                setValue("");
                setBanking(false);
                bank.reset();
              }}
              className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
            >
              Cancel
            </button>
          </div>
        </>
      ) : (
        <div className="mt-2">
          <button
            type="button"
            onClick={() => setBanking(true)}
            className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
          >
            Add to bank
          </button>
        </div>
      )}

      {/* A refused bank is shown as the backend wrote it: the detail
          names the rule that refused it — an EEO question, an answer
          carrying demographic content — and the entry stays in the
          queue, because a refusal is a reason to try again rather than
          a reason to forget the question. */}
      {bank.error ? (
        <div role="alert" className="mt-2 text-sm text-status-danger">
          <p>{bank.error.message}</p>
          {bank.error instanceof ApiProblem && bank.error.traceId ? (
            <p className="mt-1 text-xs text-muted-safe">
              Trace: <code>{bank.error.traceId}</code>
            </p>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function isNotImplemented(error: unknown): boolean {
  // A deployment running an API without the queue has no failure log,
  // which reads as the same thing as no entries to triage. Only a
  // real failure is worth a screen.
  return error instanceof ApiProblem && error.isNotImplemented;
}

function BankedAnswerRow({ answer }: { answer: BankedAnswer }) {
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(answer.answer);

  const approve = useMutation({
    mutationFn: () =>
      api.patchAnswerBankAnswer(answer.id, { approved: !answer.approved }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["answer-bank"] });
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteAnswerBankAnswer(answer.id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["answer-bank"] });
    },
  });
  // The edit itself. This button used to close the editor and write
  // nothing, which left the candidate looking at their new text while
  // every form the bank served went on using the old answer.
  const save = useMutation({
    mutationFn: () => api.patchAnswerBankAnswer(answer.id, { answer: value.trim() }),
    onSuccess: () => {
      // The list is re-read rather than patched: what a saved answer
      // means to the bank - approved, needing adaptation, variants it
      // now covers - is the server's to say, not this row's to guess.
      void client.invalidateQueries({ queryKey: ["answer-bank"] });
      setEditing(false);
    },
  });

  return (
    <li className="border-b border-border-subtle pb-4 last:border-b-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-medium">{answer.canonical_question}</p>
        <StatusBadge status={answer.approved ? "success" : "action"}>
          {answer.approved ? "Approved" : "Not approved"}
        </StatusBadge>
      </div>

      {editing ? (
        <>
          <label htmlFor={`bank-${answer.id}`} className="mt-2 block text-sm font-medium">
            Answer
          </label>
          <textarea
            id={`bank-${answer.id}`}
            value={value}
            rows={3}
            onChange={(event) => setValue(event.target.value)}
            className="mt-1 w-full rounded-md border border-input bg-input px-3 py-2 text-sm"
          />
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              onClick={() => void save.mutate()}
              disabled={save.isPending}
              className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
            >
              {save.isPending ? "Saving" : "Save answer"}
            </button>
            <button
              type="button"
              onClick={() => {
                setValue(answer.answer);
                setEditing(false);
              }}
              className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
            >
              Cancel
            </button>
          </div>
        </>
      ) : (
        <p className="mt-1 text-sm">{answer.answer}</p>
      )}

      {answer.variants.length > 0 ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-sm font-medium">
            {answer.variants.length} question variant
            {answer.variants.length === 1 ? "" : "s"} this answer covers
          </summary>
          <ul className="mt-1 list-disc pl-5 text-sm text-secondary">
            {answer.variants.map((variant) => (
              <li key={variant}>{variant}</li>
            ))}
          </ul>
        </details>
      ) : null}

      <p className="mt-1 text-xs text-secondary">
        {answer.needs_adaptation
          ? "This answer needs adapting before it is sent."
          : "This answer is used as written."}
        {answer.source_application_id
          ? ` Saved from application ${answer.source_application_id}.`
          : " Typed by you."}
      </p>

      <div className="mt-2 flex gap-2">
        <button
          type="button"
          onClick={() => setEditing((was) => !was)}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Edit answer
        </button>
        <button
          type="button"
          onClick={() => void approve.mutate()}
          disabled={approve.isPending}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          {answer.approved ? "Withdraw approval" : "Approve answer"}
        </button>
        <button
          type="button"
          onClick={() => void remove.mutate()}
          disabled={remove.isPending}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          Delete answer
        </button>
      </div>
      {approve.error ? (
        <p role="alert" className="mt-2 text-sm text-status-danger">
          {approve.error.message}
        </p>
      ) : null}
      {remove.error ? (
        <p role="alert" className="mt-2 text-sm text-status-danger">
          {remove.error.message}
        </p>
      ) : null}
      {/* A refused edit is shown as the backend wrote it: the detail
          names what it would not accept, and the trace id is what makes
          the failure findable afterwards. The editor stays open, because
          closing it would throw away the text the candidate just wrote. */}
      {save.error ? (
        <div role="alert" className="mt-2 text-sm text-status-danger">
          <p>{save.error.message}</p>
          {save.error instanceof ApiProblem && save.error.traceId ? (
            <p className="mt-1 text-xs text-muted-safe">
              Trace: <code>{save.error.traceId}</code>
            </p>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}
