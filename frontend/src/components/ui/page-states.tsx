/**
 * Shared page states (plan F1, Task 4).
 *
 * Moved here from `components/layout/PageStates.tsx`
 * so the composed patterns live next to the primitives
 * they build on. `components/layout/PageStates.tsx`
 * re-exports them, so existing importers keep working.
 *
 * Every route renders real loading, empty and error
 * states from the start, so the shell is never a blank
 * screen. `ErrorState` translates an `ApiProblem` into
 * a message that names the reason - a blocked action
 * says which rule refused it, not "something went
 * wrong".
 */

import { ApiProblem } from "@/lib/api";

export function LoadingState({ label = "Loading" }: { label?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-lg border border-border-subtle p-6"
    >
      <span className="text-sm text-secondary">{label}&hellip;</span>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border border-dashed border-border p-8 text-center">
      <h2 className="text-lg font-semibold">{title}</h2>
      <p className="mx-auto mt-2 max-w-prose text-sm text-secondary">{description}</p>
      {action ? <div className="mt-4 flex justify-center">{action}</div> : null}
    </div>
  );
}

export function ErrorState({ error }: { error: unknown }) {
  // Every failure the API produces is an ApiProblem with a `code`, so the UI
  // can be specific instead of guessing.
  if (error instanceof ApiProblem) {
    const heading = error.isBlocked
      ? "Blocked by policy"
      : error.needsUserAction
        ? "Waiting for you"
        : error.isAuthenticationRequired
          ? "Sign in required"
          : error.isNotImplemented
            ? "Not available yet"
            : "Something went wrong";
    return (
      <div
        role="alert"
        className="rounded-lg border border-status-danger bg-status-danger-surface p-6"
      >
        <h2 className="text-base font-semibold">{heading}</h2>
        <p className="mt-1 text-sm text-secondary">{error.message}</p>
        {error.rule ? (
          <p className="mt-2 text-xs text-muted-safe">
            Rule: <code>{error.rule}</code>
          </p>
        ) : null}
        {error.prompt ? <p className="mt-2 text-sm">{error.prompt}</p> : null}
        {error.traceId ? (
          <p className="mt-2 text-xs text-muted-safe">
            Trace: <code>{error.traceId}</code>
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <div role="alert" className="rounded-lg border border-status-danger p-6">
      <h2 className="text-base font-semibold">Something went wrong</h2>
      <p className="mt-1 text-sm text-secondary">
        {error instanceof Error ? error.message : "An unexpected error occurred."}
      </p>
    </div>
  );
}
