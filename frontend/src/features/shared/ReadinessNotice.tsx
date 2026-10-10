/**
 * The readiness notice.
 *
 * A page can load its own data while the API's readiness check is
 * failing - a proxy answering HTML, a stopped dependency - and a
 * candidate who sees a normally-populated page has no way to know
 * the system underneath is unhealthy. The notice names the
 * failure rather than replacing the page, because the page's own
 * data may still be perfectly good.
 *
 * API failures are alerts; optional capabilities use a status notice so
 * they do not interrupt someone working elsewhere on the page.
 */

import { useReadiness } from "@/lib/queries";
import { ApiProblem } from "@/lib/api";

export function ReadinessNotice() {
  const readiness = useReadiness();
  if (readiness.error !== null) {
    const error = readiness.error;
    return (
      <div
        role="alert"
        className="mb-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
      >
        <p className="font-semibold">The API is not healthy</p>
        <p className="mt-1">
          {error instanceof ApiProblem
            ? error.message
            : error instanceof Error
              ? error.message
              : "The readiness check failed."}
        </p>
        {error instanceof ApiProblem && error.traceId ? (
          <p className="mt-1 text-xs text-muted-safe">
            Trace: <code>{error.traceId}</code>
          </p>
        ) : null}
      </div>
    );
  }

  const unavailable = (readiness.data?.dependencies ?? []).filter(
    (dependency) =>
      !dependency.healthy && !["database", "redis"].includes(dependency.name),
  );
  if (unavailable.length === 0) return null;

  return (
    <div
      role="status"
      className="mb-4 rounded-lg border border-status-uncertain bg-status-action-surface p-4 text-sm"
    >
      <p className="font-semibold">Some search features need setup</p>
      <ul className="mt-2 flex flex-col gap-1 text-secondary">
        {unavailable.map((dependency) => (
          <li key={dependency.name}>
            <span className="font-medium text-primary">
              {capabilityLabel(dependency.name)}:
            </span>{" "}
            {dependency.detail ?? "This feature is currently unavailable."}
          </li>
        ))}
      </ul>
    </div>
  );
}

function capabilityLabel(name: string): string {
  switch (name) {
    case "job_search":
      return "Job discovery";
    case "fit_scoring":
      return "Fit scoring";
    case "llm_gateway":
      return "AI assistance";
    default:
      return name.replaceAll("_", " ");
  }
}
