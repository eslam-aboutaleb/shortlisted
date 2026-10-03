/**
 * Wizard step 4 — salary expectations (sub-plan 2.6.3).
 *
 * Expectations are entered in EGP and USD, each with its
 * own period. The EGP figure is previewed in USD live,
 * using the indicative seed rate: the real FX providers
 * land in Session 3, so every converted figure is
 * labelled "indicative" and never presented as a quote.
 */

import { ErrorSummary, SelectField, TextField } from "../components/Field";
import { formatUsd, indicativeUsdPreview } from "../seed";
import { SALARY_PERIODS, type OnboardingDraft, type SalaryPeriod } from "../types";
import type { FieldErrors } from "../validation";

interface StepSalaryProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

export function StepSalary({ draft, errors, onUpdate }: StepSalaryProps) {
  const preview = indicativeUsdPreview(draft.salaryEgp, draft.salaryUsd.period);
  const previewPeriod = SALARY_PERIODS.find(
    (option) => option.value === draft.salaryUsd.period,
  );

  return (
    <section aria-labelledby="step-salary-heading">
      <h2 id="step-salary-heading" className="mb-1 text-lg font-semibold">
        What are your salary expectations?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Enter a floor in either currency. Postings below it are filtered out; postings
        with no disclosed salary are kept and labelled, never hidden.
      </p>

      <ErrorSummary errors={pickSalaryErrors(errors)} />

      <div className="mb-4 rounded-lg border border-border-subtle p-4">
        {/* A text input, not number: a number field silently
            drops characters like the comma in "30,000", while
            here the candidate sees what they typed and gets a
            precise validation message. */}
        <TextField
          id="salary-egp"
          label="Minimum salary in EGP"
          hint="Whole pounds, for example: 30000"
          inputMode="numeric"
          value={draft.salaryEgp.amount}
          error={errors["salary-egp"]}
          onChange={(event) =>
            onUpdate({
              salaryEgp: {
                ...draft.salaryEgp,
                amount: event.target.value,
              },
            })
          }
        />
        <SelectField
          id="salary-egp-period"
          label="EGP period"
          value={draft.salaryEgp.period}
          options={SALARY_PERIODS}
          onChange={(event) =>
            onUpdate({
              salaryEgp: {
                ...draft.salaryEgp,
                period: event.target.value as SalaryPeriod,
              },
            })
          }
        />
        {preview !== null && previewPeriod ? (
          <p
            role="status"
            aria-live="polite"
            data-testid="salary-preview"
            className="mt-2 rounded-md bg-accent-subtle p-3 text-sm"
          >
            ≈ {formatUsd(preview)} USD {previewPeriod.label}{" "}
            <span className="text-xs text-muted-safe">
              (indicative conversion at a static seed rate — not a live quote)
            </span>
          </p>
        ) : null}
      </div>

      <div className="mb-4 rounded-lg border border-border-subtle p-4">
        <TextField
          id="salary-usd"
          label="Minimum salary in USD"
          hint="Whole dollars, for example: 1500"
          inputMode="numeric"
          value={draft.salaryUsd.amount}
          error={errors["salary-usd"]}
          onChange={(event) =>
            onUpdate({
              salaryUsd: {
                ...draft.salaryUsd,
                amount: event.target.value,
              },
            })
          }
        />
        <SelectField
          id="salary-usd-period"
          label="USD period"
          value={draft.salaryUsd.period}
          options={SALARY_PERIODS}
          onChange={(event) =>
            onUpdate({
              salaryUsd: {
                ...draft.salaryUsd,
                period: event.target.value as SalaryPeriod,
              },
            })
          }
        />
      </div>
    </section>
  );
}

function pickSalaryErrors(errors: FieldErrors): FieldErrors {
  const picked: FieldErrors = {};
  if (errors.salary) picked.salary = errors.salary;
  if (errors["salary-egp"]) picked["salary-egp"] = errors["salary-egp"];
  if (errors["salary-usd"]) picked["salary-usd"] = errors["salary-usd"];
  return picked;
}
