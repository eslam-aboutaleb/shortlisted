/**
 * The plan's warnings (spec §41).
 *
 * The planner's warnings are things the candidate should weigh
 * before submitting that are not failures - "this form asks
 * about work authorization, which only you can answer". They
 * are shown beside the readiness checklist rather than inside
 * it, because a warning does not by itself block a submission
 * and a panel that mixed the two would stop explaining which.
 */

export function WarningsList({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) {
    return (
      <section
        aria-label="Warnings"
        className="rounded-lg border border-border-subtle p-4"
      >
        <h2 className="text-sm font-semibold">Warnings</h2>
        <p className="mt-1 text-sm text-secondary">No warnings for this application.</p>
      </section>
    );
  }
  return (
    <section
      aria-label="Warnings"
      className="rounded-lg border border-status-action bg-status-action-surface p-4"
    >
      <h2 className="text-sm font-semibold">Warnings ({warnings.length})</h2>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
        {warnings.map((warning) => (
          <li key={warning}>{warning}</li>
        ))}
      </ul>
    </section>
  );
}
