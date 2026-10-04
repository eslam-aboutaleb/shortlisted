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
 * It is deliberately an `alert`: the condition needs announcing,
 * not decorating.
 */

import { useReadiness } from "@/lib/queries";
import { ApiProblem } from "@/lib/api";

export function ReadinessNotice() {
  const readiness = useReadiness();
  if (readiness.error === null) return null;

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