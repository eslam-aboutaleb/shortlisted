import type { ToolCallReceipt } from "@/lib/api";

const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" ? (value as Record<string, unknown>) : {};
const scalar = (value: unknown, fallback: string) =>
  typeof value === "string" || typeof value === "number" ? String(value) : fallback;
const strings = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === "string")
    : [];

export function SearchResults({
  receipt,
  onInspect,
  onPrepare,
}: {
  receipt: ToolCallReceipt;
  onInspect: (jobId: string) => void;
  onPrepare: (jobId: string) => void;
}) {
  const output = receipt.output_result;
  if (
    !output ||
    typeof output !== "object" ||
    !("jobs" in output) ||
    !Array.isArray(output.jobs)
  )
    return null;
  const jobs: unknown[] = output.jobs;
  const diagnostic = record(record(output).diagnostics);
  const messages: Record<string, string> = {
    matches_found: "Matching listings found; review eligibility before applying.",
    partial_results: "Some sources failed. These results do not cover the full search.",
    no_matches: "The responding sources returned no matching listings.",
    all_excluded: "Listings were found, but none passed your current filters and checks.",
    source_failure: "The search is incomplete because a source failed or timed out.",
    source_unavailable: "No job source could be queried. Check your source connections.",
  };
  const explanation = messages[String(diagnostic.outcome)];
  return (
    <section aria-label="Saved search results" className="mt-3 space-y-3">
      {explanation ? <p role="status">{explanation}</p> : null}
      {Object.keys(record(diagnostic.exclusion_reasons)).length ? (
        <p className="text-sm">
          Exclusion reasons:{" "}
          {Object.entries(record(diagnostic.exclusion_reasons))
            .map(([reason, count]) => `${reason.replaceAll("_", " ")}: ${String(count)}`)
            .join(" · ")}
        </p>
      ) : null}
      {"status" in output && output.status === "partial" ? (
        <p role="status">
          Some sources or listing checks were unavailable. Available results are shown
          below; expand the receipt for details.
        </p>
      ) : null}
      {Object.entries(record(record(output).source_health)).length ? (
        <details>
          <summary className="cursor-pointer font-medium">
            Observed source coverage
          </summary>
          <p>
            These checks describe this search's observed results, not every employer
            board.
          </p>
          <ul className="space-y-2 text-sm">
            {Object.entries(record(record(output).source_health)).map(([name, value]) => {
              const health = record(value);
              return (
                <li key={name}>
                  <strong>{name}</strong>: {scalar(health.last_fetch_status, "unknown")} ·
                  {scalar(health.checked_count, "0")} checked ·{" "}
                  {scalar(health.failed_count, "0")} failed ·
                  {scalar(health.verified_geographic_scope_count, "0")} with verified
                  geographic scope · Duplicate ratio:{" "}
                  {typeof health.duplicate_ratio === "number"
                    ? `${Math.round(health.duplicate_ratio * 100)}%`
                    : "unknown"}
                  .
                  {typeof health.last_error === "string" ? (
                    <p>Source issue: {health.last_error}</p>
                  ) : null}
                  <p>
                    Last successful fetch:{" "}
                    {typeof health.last_successful_fetch === "string"
                      ? new Date(health.last_successful_fetch).toLocaleString()
                      : "Never verified"}
                  </p>
                </li>
              );
            })}
          </ul>
        </details>
      ) : null}
      {jobs.slice(0, 20).map((item) => {
        if (
          !item ||
          typeof item !== "object" ||
          !("id" in item) ||
          typeof item.id !== "string" ||
          !("title" in item) ||
          typeof item.title !== "string"
        )
          return null;
        const id = item.id;
        const verification = record(record(item).verification);
        const reasons = strings(record(record(item).ranking).reasons);
        return (
          <article key={id} className="rounded-lg border border-border bg-canvas p-3">
            <h3 className="font-semibold">{item.title}</h3>
            {"company" in item && typeof item.company === "string" ? (
              <p>{item.company}</p>
            ) : null}
            <p className="mt-1 text-xs text-secondary">
              Eligibility needs review before submission.
            </p>
            {typeof verification.geographic_hiring === "string" ? (
              <p className="text-xs">
                Geographic hiring: {verification.geographic_hiring} · Personal work
                authorization: unknown
              </p>
            ) : null}
            {reasons.length ? (
              <ul className="text-xs text-secondary">
                {reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            ) : null}
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                className="rounded-lg bg-accent px-3 py-1.5 text-white"
                onClick={() => onInspect(id)}
              >
                Inspect role
              </button>
              <button
                type="button"
                className="rounded-lg border border-border px-3 py-1.5"
                onClick={() => onPrepare(id)}
              >
                Prepare for review
              </button>
            </div>
          </article>
        );
      })}
      {"excluded_jobs" in output &&
      Array.isArray(output.excluded_jobs) &&
      output.excluded_jobs.length ? (
        <details>
          <summary>Excluded listings ({output.excluded_jobs.length})</summary>
          <ul>
            {output.excluded_jobs.map((value: unknown) => {
              const item = record(value);
              if (typeof item.id !== "string" || typeof item.title !== "string")
                return null;
              const id = item.id;
              return (
                <li key={id} className="my-2">
                  <p>{item.title}</p>
                  <p>{strings(item.excluded_reasons).join(", ").replaceAll("_", " ")}</p>
                  <button className="underline" onClick={() => onInspect(id)}>
                    Inspect excluded role
                  </button>
                </li>
              );
            })}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
