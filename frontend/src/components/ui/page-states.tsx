/**
 * Shared page states (plan F1, Task 4).
 *
 * They live here, alongside the primitives and
 * composed patterns they build on. The old layout
 * re-export shim is gone, so every importer - pages
 * and router included - names this path directly.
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
      className="flex items-center gap-3 rounded-lg border border-border-subtle bg-raised p-5 shadow-sm"
    >
      <span
        aria-hidden="true"
        className="h-2.5 w-2.5 shrink-0 rounded-full bg-accent motion-safe:animate-pulse"
      />
      <span className="text-sm font-medium text-secondary">{label}&hellip;</span>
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
    <div className="rounded-lg border border-dashed border-border-strong bg-raised/60 px-5 py-10 text-center sm:px-8">
      <span
        aria-hidden="true"
        className="mx-auto flex h-10 w-10 items-center justify-center rounded-full border border-border-subtle bg-canvas text-lg font-medium text-secondary"
      >
        —
      </span>
      <h2 className="mt-4 text-lg font-semibold tracking-tight">{title}</h2>
      <p className="mx-auto mt-2 max-w-prose text-sm leading-6 text-secondary">
        {description}
      </p>
      {action ? <div className="mt-5 flex justify-center">{action}</div> : null}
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
