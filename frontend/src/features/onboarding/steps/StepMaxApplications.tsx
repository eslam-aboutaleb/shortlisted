/**
 * Wizard step 5 — maximum applications.
 *
 * Per-cycle budgets, each with a hard upper bound the
 * backend enforces (`SearchLimits`). The bounds are shown
 * as hints so an out-of-range value is a validation
 * error here, not a surprise 422 later.
 */

import { ErrorSummary, NumberField } from "../components/Field";
import type { OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

const LIMIT_FIELDS: ReadonlyArray<{
  readonly key: keyof OnboardingDraft["limits"];
  readonly label: string;
  readonly hint: string;
}> = [
  {
    key: "discover",
    label: "Jobs to discover per cycle",
    hint: "0–500. Default 50.",
  },
  {
    key: "shortlist",
    label: "Jobs to shortlist per cycle",
    hint: "0–200. Default 25.",
  },
  {
    key: "prepare",
    label: "Applications to prepare per cycle",
    hint: "0–100. Default 10.",
  },
  {
    key: "submit",
    label: "Applications to submit per cycle",
    hint: "0–50. Default 0: applications are prepared for your review and never auto-submitted until you raise this.",
  },
];

interface StepMaxApplicationsProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

export function StepMaxApplications({
  draft,
  errors,
  onUpdate,
}: StepMaxApplicationsProps) {
  return (
    <section aria-labelledby="step-limits-heading">
      <h2 id="step-limits-heading" className="mb-1 text-lg font-semibold">
        How many applications per cycle?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Caps on what one discovery cycle may do, so a run cannot run away from you.
      </p>

      <ErrorSummary errors={errors} />

      <div className="flex flex-col gap-1">
        {LIMIT_FIELDS.map((field) => (
          <NumberField
            key={field.key}
            id={`limit-${field.key}`}
            label={field.label}
            hint={field.hint}
            min={0}
            value={draft.limits[field.key]}
            error={errors[`limit-${field.key}`]}
            onChange={(event) =>
              onUpdate({
                limits: {
                  ...draft.limits,
                  [field.key]: event.target.value,
                },
              })
            }
          />
        ))}
      </div>
    </section>
  );
}
