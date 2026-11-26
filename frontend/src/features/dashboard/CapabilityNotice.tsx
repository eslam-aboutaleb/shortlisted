/**
 * The one quiet place optional deployment capabilities report themselves.
 *
 * An unset LLM key or a paused provider is a property of the deployment,
 * not of whatever page the candidate is on, so it does not get a banner on
 * every screen. It gets one line here, on the dashboard, where setup
 * already lives. Core infrastructure (database, redis) is not optional
 * and never appears: its failure is the red alert in ReadinessNotice.
 */

import { useReadiness } from "@/lib/queries";

export function CapabilityNotice() {
  const readiness = useReadiness();
  const unavailable = (readiness.data?.dependencies ?? []).filter(
    (dependency) =>
      !dependency.healthy && !["database", "redis"].includes(dependency.name),
  );
  if (unavailable.length === 0) return null;

  return (
    <p role="status" className="mb-6 text-sm text-secondary">
      {unavailable
        .map(
          (dependency) =>
            `${capabilityLabel(dependency.name)} is off: ${dependency.detail ?? "unavailable"}`,
        )
        .join(" · ")}
    </p>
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
