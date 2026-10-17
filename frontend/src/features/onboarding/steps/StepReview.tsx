/**
 * Wizard step 8 — review (spec §38, §56).
 *
 * Everything the candidate chose, in the words the rest of the wizard
 * used, before anything is written. A review that paraphrases its own
 * answers is worthless: this one reads the draft, so it cannot drift
 * from what will be saved.
 *
 * **A "no" is stated as a no.** Every optional filter that is off says
 * "Any" rather than showing a blank, because a blank in a summary is
 * read as "we forgot" and "Any" is the answer the candidate actually
 * chose.
 *
 * **The button starts a search, and says so.** It is not "Finish" and
 * it is not "Save": pressing it writes the preferences and queues a
 * discovery run, which is a different thing from the writes on the
 * previous seven steps.
 */

import { Link } from "@tanstack/react-router";

import { FRESHNESS_OPTIONS, type OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface StepReviewProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onStartSearch: () => void;
  readonly starting: boolean;
}

/** One summary row: a term, and the answer as prose. */
function Row({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 border-b border-border-subtle py-2 last:border-b-0 sm:flex-row sm:gap-4">
      <dt className="text-sm font-medium text-secondary sm:w-48 sm:shrink-0">{term}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

export function StepReview({ draft, errors, onStartSearch, starting }: StepReviewProps) {
  const freshness =
    FRESHNESS_OPTIONS.find((option) => option.value === draft.maxAgeDays)?.label ??
    `${draft.maxAgeDays} days`;

  return (
    <section aria-labelledby="step-review-heading">
      <h2 id="step-review-heading" className="mb-1 text-lg font-semibold">
        Review your preferences
      </h2>
      <p className="mb-4 text-sm text-secondary">
        These are what the agent will search with. You can change any of them afterwards
        on the{" "}
        <Link to="/settings" className="underline underline-offset-2">
          Settings
        </Link>{" "}
        page.
      </p>

      {Object.keys(errors).length > 0 ? (
        <div
          role="alert"
          className="mb-4 rounded-md border border-status-danger p-3 text-sm"
        >
          <p className="font-semibold">
            Something earlier needs fixing before a search can start.
          </p>
          <ul className="mt-1 list-disc pl-5">
            {Object.entries(errors).map(([field, message]) => (
              <li key={field}>{message}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <dl className="mb-6 rounded-lg border border-border p-4">
        <Row term="CV">{draft.resumeFilename ?? "Not uploaded"}</Row>
        <Row term="Target roles">
          {draft.includedRoles.length > 0 ? draft.includedRoles.join(", ") : "None"}
        </Row>
        <Row term="Role aliases">
          {Object.keys(draft.roleAliases).length > 0
            ? Object.keys(draft.roleAliases).join(", ")
            : "None"}
        </Row>
        <Row term="Locations">
          {draft.locations.length > 0 ? draft.locations.join(", ") : "None"}
        </Row>
        <Row term="Remote scope">{humanise(draft.remoteScope)}</Row>
        <Row term="Salary expectations">{salaryLine(draft)}</Row>
        <Row term="Per-cycle limits">
          {`Discover ${draft.limits.discover}, shortlist ${draft.limits.shortlist}, prepare ${draft.limits.prepare}, submit ${draft.limits.submit}`}
        </Row>
        <Row term="Excluded companies">
          {draft.excludedCompanies.length > 0
            ? draft.excludedCompanies.join(", ")
            : "None — no company is filtered out"}
        </Row>
        <Row term="Preferred companies">
          {draft.preferredCompanies.length > 0
            ? draft.preferredCompanies.join(", ")
            : "None — no company is ranked up"}
        </Row>
        <Row term="Company matching">{humanise(draft.companyMatchMode)}</Row>
        <Row term="Employment types">{listOrAny(draft.employmentTypes)}</Row>
        <Row term="Seniority levels">{listOrAny(draft.seniorityLevels)}</Row>
        <Row term="Job freshness">{freshness}</Row>
        <Row term="Complexity ceiling">{humanise(draft.complexityCeiling)}</Row>
        <Row term="Easy apply only">
          {draft.easyApplyOnly
            ? "Yes — only easy-apply postings"
            : "Any — easy apply is not required"}
        </Row>
        <Row term="Disclosed salary only">
          {draft.requireDisclosedSalary
            ? "Yes — postings that state no salary are filtered out"
            : "Any — postings with no stated salary are kept and labelled"}
        </Row>
        <Row term="Required technologies">
          {draft.technologies.length > 0 ? draft.technologies.join(", ") : "Any"}
        </Row>
        <Row term="Minimum experience">
          {draft.minExperienceYears === "0"
            ? "Any — no floor set"
            : `${draft.minExperienceYears} years`}
        </Row>
      </dl>

      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={onStartSearch}
          disabled={starting || Object.keys(errors).length > 0}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
        >
          {starting ? "Starting…" : "Start job search"}
        </button>
        <p className="text-xs text-muted-safe">
          Starting a search saves these preferences and queues one discovery cycle. It
          does not apply to anything on your behalf.
        </p>
      </div>
    </section>
  );
}

/**
 * Both salary floors, or a statement that none was set.
 *
 * A floor that is not set is "Any", not "0": a zero floor would filter
 * out every unpaid posting, which is a decision nobody made.
 */
function salaryLine(draft: OnboardingDraft): string {
  const parts: string[] = [];
  if (draft.salaryEgp.amount.trim() !== "") {
    parts.push(`${draft.salaryEgp.amount} EGP ${draft.salaryEgp.period.toLowerCase()}`);
  }
  if (draft.salaryUsd.amount.trim() !== "") {
    parts.push(`${draft.salaryUsd.amount} USD ${draft.salaryUsd.period.toLowerCase()}`);
  }
  return parts.length > 0 ? parts.join(" · ") : "Any — no salary floor set";
}

function listOrAny(values: readonly string[]): string {
  return values.length > 0 ? values.map(humanise).join(", ") : "Any";
}

function humanise(value: string): string {
  return value
    .split("_")
    .map((word, index) =>
      index === 0
        ? word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
        : word.toLowerCase(),
    )
    .join(" ");
}
