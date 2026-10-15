/**
 * Profile (spec §20, §21).
 *
 * The extracted profile plus the career facts behind it. The
 * page's job is to make the boundary visible: everything here was
 * read out of the candidate's own documents, and each fact still
 * points at the passage it came from. A fact the candidate does
 * not want sent on applications says so, and the list of facts
 * that may be used is shown rather than assumed.
 */

import { useMemo } from "react";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { useQuery } from "@tanstack/react-query";
import { api, ApiProblem, type CareerFact } from "@/lib/api";

import { ReadinessNotice } from "@/features/shared/ReadinessNotice";

const RESOURCE_STALE_MS = 30_000;

function useProfile() {
  return useQuery({
    queryKey: ["profile"],
    queryFn: () => api.getProfile(),
    staleTime: RESOURCE_STALE_MS,
  });
}

function useFacts() {
  return useQuery({
    queryKey: ["career-facts"],
    queryFn: () => api.listCareerFacts(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/** "2021-01" -> "Jan 2021"; a date the posting never stated stays null. */
export function formatMonth(value: string | null): string | null {
  if (value === null || value.length < 7) return null;
  const date = new Date(`${value.slice(0, 7)}-01T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString("en-US", {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

/**
 * The 404 the API answers a profile read with before a CV has been
 * uploaded: "no profile yet; upload a CV first" is the documented
 * empty state, not a failure, so the page renders its own empty
 * guidance instead of an error the candidate cannot act on.
 */
function isNoProfileYet(error: unknown): boolean {
  return error instanceof ApiProblem && error.status === 404 && error.code === "profile";
}

export function ProfilePage() {
  const profile = useProfile();
  const facts = useFacts();

  const grouped = useMemo(() => {
    const byCategory = new Map<string, CareerFact[]>();
    for (const fact of facts.data ?? []) {
      const bucket = byCategory.get(fact.category) ?? [];
      bucket.push(fact);
      byCategory.set(fact.category, bucket);
    }
    return [...byCategory.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [facts.data]);

  if (profile.isPending || facts.isPending) {
    return (
      <>
        <PageHeader title="Profile" description="Loading your profile." />
        <LoadingState label="Loading your profile" />
      </>
    );
  }

  if (profile.error && !isNoProfileYet(profile.error)) {
    return (
      <>
        <PageHeader title="Profile" description="Your profile could not be loaded." />
        <ErrorState error={profile.error} />
      </>
    );
  }

  const details = profile.data;

  return (
    <>
      <PageHeader
        title="Profile"
        description="What was read out of your CV, and the passage each fact came from."
      />
      <ReadinessNotice />

      {details ? (
        <section
          aria-label="Your details"
          className="mb-6 rounded-lg border border-border-subtle p-4"
        >
          <h2 className="text-sm font-semibold">Your details</h2>
          <dl className="mt-3 grid gap-3 sm:grid-cols-2">
            <Field term="Name">{details.full_name}</Field>
            <Field term="Email">{details.email}</Field>
            <Field term="Phone">{details.phone ?? "Not stated"}</Field>
            <Field term="Headline">{details.headline ?? "Not stated"}</Field>
            <Field term="Location">
              {[details.location_city, details.location_country]
                .filter((part): part is string => part !== null && part.length > 0)
                .join(", ") || "Not stated"}
            </Field>
            <Field term="Links">
              {details.links.length > 0 ? (
                <ul>
                  {details.links.map((link) => (
                    <li key={link} className="break-all">
                      {link}
                    </li>
                  ))}
                </ul>
              ) : (
                "None"
              )}
            </Field>
          </dl>
          {details.summary ? <p className="mt-3 text-sm">{details.summary}</p> : null}
          <p className="mt-3 text-xs text-secondary">
            Extracted from your CV. Nothing here was added by hand, and nothing is
            inferred about you beyond what the document says.
          </p>
        </section>
      ) : null}

      {facts.error ? <ErrorState error={facts.error} /> : null}

      {grouped.length === 0 ? (
        <EmptyState
          title="No career facts"
          description="Upload your CV to extract facts. Each one keeps a link to the passage it came from."
        />
      ) : null}

      {grouped.map(([category, entries]) => (
        <section
          key={category}
          aria-label={`${category} facts`}
          className="mb-6 rounded-lg border border-border-subtle p-4"
        >
          <h2 className="text-sm font-semibold capitalize">{category}</h2>
          <ul className="mt-3 space-y-4">
            {entries.map((fact) => (
              <li
                key={fact.id}
                className="border-b border-border-subtle pb-4 last:border-b-0 last:pb-0"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <p className="font-medium">
                    {fact.title}
                    {fact.organization ? (
                      <span className="font-normal text-secondary">
                        {` — ${fact.organization}`}
                      </span>
                    ) : null}
                  </p>
                  <StatusBadge
                    status={fact.allowed_for_application ? "success" : "action"}
                  >
                    {fact.allowed_for_application ? "Used on applications" : "Never sent"}
                  </StatusBadge>
                </div>
                <p className="mt-1 text-xs text-secondary">
                  {fact.origin === "resume"
                    ? "Read from your CV"
                    : `Origin: ${fact.origin}`}
                  {fact.started_on
                    ? ` · ${formatMonth(fact.started_on)} to ${
                        fact.is_current
                          ? "present"
                          : (formatMonth(fact.ended_on) ?? "unknown")
                      }`
                    : ""}
                  {fact.months_duration !== null
                    ? ` · ${fact.months_duration} months`
                    : ""}
                </p>
                {fact.description ? (
                  <p className="mt-1 text-sm">{fact.description}</p>
                ) : null}
                {fact.evidence.length > 0 ? (
                  <details className="mt-2">
                    <summary className="cursor-pointer text-sm font-medium">
                      Where this came from
                    </summary>
                    <ul className="mt-1 space-y-1 text-sm text-secondary">
                      {fact.evidence.map((span) => (
                        <li key={`${span.source_id}-${span.start}`}>
                          {span.section ? `${span.section}: ` : ""}
                          &ldquo;{span.excerpt}&rdquo;
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : (
                  <p className="mt-2 text-sm text-status-uncertain">
                    This fact has no passage attached, so it cannot be checked against
                    your CV.
                  </p>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}

function Field({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-medium text-secondary">{term}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}
