/**
 * Wizard step 6 — excluded companies (spec §38, §56).
 *
 * Two lists over the same matching rule: companies whose postings are
 * filtered out, and companies whose postings are ranked up. Both are
 * optional; neither is a judgement the wizard can make for the
 * candidate, so both start empty and say what they do.
 *
 * The two rules the step refuses to let through are here because the
 * settings page cannot express them either: a blank company name, and
 * a company that is both excluded and preferred. The second is a
 * genuine contradiction — the same posting would be filtered out and
 * ranked up, with nothing saying which wins — so it is refused at the
 * point of entry rather than persisted.
 */

import { useState } from "react";

import { TextField } from "../components/Field";
import { COMPANY_MATCH_MODES, type OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface StepExcludedCompaniesProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

/** One list of company names, with an entry field and per-entry removal. */
function CompanyList({
  legend,
  description,
  listName,
  values,
  entryLabel,
  addLabel,
  removeLabel,
  errorFor,
  onAdd,
  onRemove,
  onEdit,
}: {
  readonly legend: string;
  readonly description: string;
  readonly listName: string;
  readonly values: readonly string[];
  readonly entryLabel: string;
  readonly addLabel: string;
  readonly removeLabel: string;
  readonly errorFor: (index: number) => string | undefined;
  readonly onAdd: (value: string) => void;
  readonly onRemove: (index: number) => void;
  readonly onEdit: (index: number, value: string) => void;
}) {
  const [entry, setEntry] = useState("");

  return (
    <div className="mb-6">
      <h3 className="text-sm font-semibold">{legend}</h3>
      <p className="mb-2 text-sm text-secondary">{description}</p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const value = entry.trim();
          if (!value) return;
          onAdd(value);
          setEntry("");
        }}
        className="flex items-start gap-2"
      >
        <div className="flex-1">
          <TextField
            id={`new-${listName}`}
            label={entryLabel}
            value={entry}
            onChange={(event) => setEntry(event.target.value)}
          />
        </div>
        <button
          type="submit"
          className="mt-7 rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
        >
          {addLabel}
        </button>
      </form>

      {values.length === 0 ? (
        <p className="mt-2 rounded-lg border border-dashed border-border p-4 text-sm text-secondary">
          {`No ${listName} yet.`}
        </p>
      ) : (
        <ul aria-label={legend} className="mt-3 flex flex-col gap-2">
          {values.map((company, index) => (
            <li key={`${company}-${index}`} className="flex items-start gap-2">
              <div className="flex-1">
                <TextField
                  id={`${listName}-${index}`}
                  label={`${entryLabel} ${index + 1}`}
                  value={company}
                  error={errorFor(index)}
                  onChange={(event) => onEdit(index, event.target.value)}
                />
              </div>
              <button
                type="button"
                onClick={() => onRemove(index)}
                className="mt-7 rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
              >
                {removeLabel}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function StepExcludedCompanies({
  draft,
  errors,
  onUpdate,
}: StepExcludedCompaniesProps) {
  return (
    <section aria-labelledby="step-companies-heading">
      <h2 id="step-companies-heading" className="mb-1 text-lg font-semibold">
        Any companies to exclude?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Optional. Excluding a company filters its postings out of discovery; preferring
        one ranks its postings up without filtering anything out.
      </p>

      {errors.companies ? (
        <p
          role="alert"
          className="mb-4 rounded-md border border-status-danger p-3 text-sm"
        >
          {errors.companies}
        </p>
      ) : null}

      <CompanyList
        legend="Excluded companies"
        description="Postings from these employers are filtered out of discovery."
        listName="excluded-companies"
        values={draft.excludedCompanies}
        entryLabel="Excluded company"
        addLabel="Add excluded company"
        removeLabel="Remove"
        errorFor={(index) => errors[`excluded-company-${index}`]}
        onAdd={(value) =>
          onUpdate({ excludedCompanies: addUnique(draft.excludedCompanies, value) })
        }
        onRemove={(index) =>
          onUpdate({
            excludedCompanies: draft.excludedCompanies.filter((_, i) => i !== index),
          })
        }
        onEdit={(index, value) =>
          onUpdate({
            excludedCompanies: draft.excludedCompanies.map((entry, i) =>
              i === index ? value : entry,
            ),
          })
        }
      />

      <CompanyList
        legend="Preferred companies"
        description="Postings from these employers are ranked up, never filtered out."
        listName="preferred-companies"
        values={draft.preferredCompanies}
        entryLabel="Preferred company"
        addLabel="Add preferred company"
        removeLabel="Remove"
        errorFor={(index) => errors[`preferred-company-${index}`]}
        onAdd={(value) =>
          onUpdate({ preferredCompanies: addUnique(draft.preferredCompanies, value) })
        }
        onRemove={(index) =>
          onUpdate({
            preferredCompanies: draft.preferredCompanies.filter((_, i) => i !== index),
          })
        }
        onEdit={(index, value) =>
          onUpdate({
            preferredCompanies: draft.preferredCompanies.map((entry, i) =>
              i === index ? value : entry,
            ),
          })
        }
      />

      <div className="max-w-sm">
        <label htmlFor="company-match-mode" className="mb-1 block text-sm font-medium">
          How company names are matched
        </label>
        <select
          id="company-match-mode"
          value={draft.companyMatchMode}
          onChange={(event) => onUpdate({ companyMatchMode: event.target.value })}
          className="w-full rounded-md border border-input bg-input px-3 py-2 text-sm"
        >
          {COMPANY_MATCH_MODES.map((mode) => (
            <option key={mode.value} value={mode.value}>
              {mode.label}
            </option>
          ))}
        </select>
        {errors.companyMatchMode ? (
          <p role="alert" className="mt-1 text-sm text-status-danger-label">
            {errors.companyMatchMode}
          </p>
        ) : null}
        <p className="mt-1 text-xs text-muted-safe">
          Applies to both lists. A regular expression is the candidate&apos;s own pattern;
          an invalid one is refused rather than stored.
        </p>
      </div>
    </section>
  );
}

/**
 * Add a company unless it is already in the list.
 *
 * A repeated exclusion is not a stronger preference; it is a duplicate
 * that would show up twice in the review summary.
 */
function addUnique(values: readonly string[], value: string): string[] {
  return values.includes(value) ? [...values] : [...values, value];
}
