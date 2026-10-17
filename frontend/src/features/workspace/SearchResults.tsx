import type { ToolCallReceipt } from "@/lib/api";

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
  return (
    <section aria-label="Saved search results" className="mt-3 space-y-3">
      {"status" in output && output.status === "partial" ? (
        <p role="status">
          Some sources failed. Available results are shown below; expand the receipt for
          source details.
        </p>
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
        return (
          <article key={id} className="rounded-lg border border-border bg-canvas p-3">
            <h3 className="font-semibold">{item.title}</h3>
            {"company" in item && typeof item.company === "string" ? (
              <p>{item.company}</p>
            ) : null}
            <p className="mt-1 text-xs text-secondary">
              Eligibility needs review before submission.
            </p>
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
    </section>
  );
}
