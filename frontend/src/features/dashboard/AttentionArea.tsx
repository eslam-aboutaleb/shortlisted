/**
 * "What needs your attention": the work on this page that only the
 * candidate can move.
 *
 * Every number here is copied from the dashboard summary the five cards
 * already read, and every status it counts is copied from that summary's
 * `card_statuses`. There is no second read, no local count and no
 * inference: the page already asked the server what it needs to know, and
 * asking twice is how two numbers start disagreeing.
 *
 * Three consequences of that, all deliberate:
 *
 *  - **A status the summary does not publish is never rendered.** The
 *    backend counts `READY_FOR_REVIEW`, `SUBMISSION_UNCERTAIN` and
 *    `BLOCKED` today, and publishes them; `DRY_RUN_COMPLETED` is in the
 *    table below so the day it is published it appears, but until then
 *    there is no row for it — a row reading 0 would be a measurement
 *    nobody took, which is the same rule the funnel's `filtered` stage
 *    follows.
 *  - **One number is never split into two rows.** `needs_your_input`
 *    counts blocked *and* uncertain work under a single number, so the
 *    two statuses are named inside one row rather than being counted
 *    twice.
 *  - **A card whose statuses are not published still says so.** The
 *    number stands, and the row says the API did not state what it
 *    counts, the way the cards above do.
 */

import { Link } from "@tanstack/react-router";

import { LoadingState } from "@/components/ui/page-states";
import { ApiProblem, type DashboardSummary } from "@/lib/api";
import { DASHBOARD_CARDS } from "@/features/jobs/types";

/**
 * The statuses that mean a person has to act, and what each one means in
 * a sentence. Kept as one table so a row never invents a meaning the
 * status name does not carry.
 */
const ATTENTION_MEANINGS: Record<string, string> = {
  READY_FOR_REVIEW: "prepared, and waiting for you to review the answers and approve",
  SUBMISSION_UNCERTAIN: "submitted, but the run could not confirm what happened",
  BLOCKED: "blocked, and waiting for you to clear it",
  DRY_RUN_COMPLETED: "a dry run finished, so nothing was submitted",
};

/**
 * The cards whose numbers count work that waits on the candidate.
 *
 * The keys are the summary's own, so the number and the label come from
 * the same document; every other card is a fact about the pipeline rather
 * than a thing to do.
 */
const ATTENTION_CARDS = [
  { key: "ready_to_apply", link: "Review applications" },
  { key: "needs_your_input", link: "Open applications" },
] as const;

interface AttentionItem {
  readonly key: string;
  readonly count: number;
  readonly label: string;
  /** The attention statuses the summary says this number counts. */
  readonly statuses: readonly string[];
  /** What the row says they mean; empty when the summary stated nothing. */
  readonly meaning: string;
  readonly link: string;
}

/**
 * The attention rows the summary supports, and only those.
 *
 * Driven by `card_statuses` rather than by the two keys this happens to
 * know: if the backend starts counting a different status under a card,
 * this follows it, and a status nothing counts produces no row at all.
 *
 * A card whose number is zero produces no row either: there is nothing in
 * it to attend to, and "0 applications needs your input" would be a claim
 * about work that is not waiting. When nothing is left, the section says
 * so once rather than listing empties.
 */
export function attentionItems(summary: DashboardSummary): AttentionItem[] {
  const items: AttentionItem[] = [];
  for (const card of ATTENTION_CARDS) {
    const published = summary.card_statuses?.[card.key] ?? [];
    const statuses = published.filter((status) => status in ATTENTION_MEANINGS);
    if (statuses.length === 0 && published.length > 0) continue;
    if (summary[card.key] === 0) continue;
    items.push({
      key: card.key,
      count: summary[card.key],
      label: cardLabel(card.key),
      statuses,
      meaning: statuses.map((status) => ATTENTION_MEANINGS[status]).join("; "),
      link: card.link,
    });
  }
  return items;
}

/** The card's label, from the same table the pipeline cards use. */
function cardLabel(key: string): string {
  return DASHBOARD_CARDS.find((card) => card.key === key)?.label ?? key;
}

/** The area itself, once the summary has answered. */
export function AttentionArea({ summary }: { summary: DashboardSummary }) {
  const items = attentionItems(summary);

  return (
    <section aria-labelledby="attention-heading" className="mt-8">
      <h2 id="attention-heading" className="mb-1 text-lg font-semibold">
        What needs your attention
      </h2>
      <p className="mb-3 text-sm text-secondary">
        Counted from the same dashboard summary as the cards, so nothing here is a second
        guess at a number.
      </p>

      {items.length === 0 ? (
        <p
          role="status"
          className="rounded-lg border border-dashed border-border p-5 text-sm text-secondary"
        >
          Nothing needs you right now. Applications waiting for your review, blocked work
          and unconfirmed submissions appear here.
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {items.map((item) => (
            <li key={item.key} className="rounded-lg border border-border bg-raised p-4">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                <p className="font-medium">
                  <span className="text-xl font-semibold">{item.count}</span>{" "}
                  {item.count === 1 ? "application" : "applications"}{" "}
                  {item.label.toLowerCase()}
                </p>
                <Link
                  to="/applications"
                  className="text-sm font-medium text-primary underline-offset-4 hover:underline"
                >
                  {item.link}
                </Link>
              </div>
              {item.meaning ? (
                <p className="mt-1 text-sm text-secondary">{item.meaning}.</p>
              ) : null}
              <p className="mt-1 text-xs text-muted-safe">
                {item.statuses.length > 0
                  ? `Counts: ${item.statuses.join(", ")}`
                  : "Counts not stated by the API"}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** While the summary the area reads is still in flight. */
export function AttentionLoading() {
  return (
    <section aria-label="What needs your attention" className="mt-8">
      <h2 className="sr-only">What needs your attention</h2>
      <LoadingState label="Loading what needs your attention" />
    </section>
  );
}

/**
 * The summary could not be read, and this area says so.
 *
 * Scoped to the section, like the funnel's refusal: the readiness notice,
 * the search activity and the rest of the page read independently, and one
 * failed read must not blank them. "There is nothing to do" and "the number
 * could not be read" are opposite situations for a candidate.
 */
export function AttentionRefusal({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  return (
    <section aria-label="What needs your attention" className="mt-8">
      <h2 className="sr-only">What needs your attention</h2>
      <div
        role="alert"
        className="rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
      >
        <p className="font-semibold">What needs your attention could not be read</p>
        <p className="mt-1">
          {problem?.message ??
            (error instanceof Error ? error.message : "Unknown failure.")}
        </p>
        {problem?.traceId ? (
          <p className="mt-1 text-xs text-muted-safe">
            Trace: <code>{problem.traceId}</code>
          </p>
        ) : null}
        <p className="mt-1 text-xs text-muted-safe">
          Nothing is listed here until the summary can be read again.
        </p>
      </div>
    </section>
  );
}
