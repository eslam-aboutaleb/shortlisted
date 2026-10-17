/**
 * Wizard step 7 — advanced filters (spec §38, §56).
 *
 * Everything the candidate can narrow discovery by, and nothing they
 * cannot: employment type, seniority, freshness, easy-apply, an
 * application-complexity ceiling, a disclosed-salary requirement, a
 * technology list and a minimum experience floor.
 *
 * Every control here is optional and defaults to the permissive
 * answer, because a wizard that filters a candidate out before they
 * have found anything has cost them their first impression of the
 * product. The two that are *not* optional are the freshness window
 * and the experience floor, both because the backend's types constrain
 * them, and both because a half-typed number must not be sent.
 *
 * The freshness control's "Any age" entry is labelled as the window it
 * actually stores. `max_age_days` is validated to be at least 1, so
 * there is no "ignore age" flag to set: offering an option that
 * quietly meant seven days would be a filter the candidate did not
 * choose.
 */

import { useState } from "react";

import { TextField } from "../components/Field";
import {
  COMPLEXITY_OPTIONS,
  EMPLOYMENT_TYPE_OPTIONS,
  FRESHNESS_OPTIONS,
  SENIORITY_OPTIONS,
  type OnboardingDraft,
} from "../types";
import type { FieldErrors } from "../validation";

interface StepAdvancedFiltersProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

/** A labelled checkbox, in the order the option list declares. */
function CheckOption({
  id,
  label,
  checked,
  onChange,
}: {
  readonly id: string;
  readonly label: string;
  readonly checked: boolean;
  readonly onChange: (checked: boolean) => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <input
        type="checkbox"
        id={id}
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <label htmlFor={id} className="text-sm">
        {label}
      </label>
    </div>
  );
}

export function StepAdvancedFilters({
  draft,
  errors,
  onUpdate,
}: StepAdvancedFiltersProps) {
  const [technology, setTechnology] = useState("");

  const toggle = <T extends string>(values: readonly T[], value: T): T[] =>
    values.includes(value)
      ? values.filter((entry) => entry !== value)
      : [...values, value];

  return (
    <section aria-labelledby="step-advanced-heading">
      <h2 id="step-advanced-heading" className="mb-1 text-lg font-semibold">
        Any filters to add?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Optional. Everything here defaults to the permissive answer, so anything you leave
        alone will not filter postings out.
      </p>

      <fieldset className="mb-6">
        <legend className="text-sm font-semibold">Employment types</legend>
        <p className="mb-2 text-sm text-secondary">Leave all unchecked to accept any.</p>
        <div className="flex flex-wrap gap-x-6 gap-y-2" data-testid="employment-types">
          {EMPLOYMENT_TYPE_OPTIONS.map((option) => (
            <CheckOption
              key={option}
              id={`employment-${option}`}
              label={humanise(option)}
              checked={draft.employmentTypes.includes(option)}
              onChange={() =>
                onUpdate({ employmentTypes: toggle(draft.employmentTypes, option) })
              }
            />
          ))}
        </div>
      </fieldset>

      <fieldset className="mb-6">
        <legend className="text-sm font-semibold">Seniority levels</legend>
        <p className="mb-2 text-sm text-secondary">Leave all unchecked to accept any.</p>
        <div className="flex flex-wrap gap-x-6 gap-y-2" data-testid="seniority-levels">
          {SENIORITY_OPTIONS.map((option) => (
            <CheckOption
              key={option}
              id={`seniority-${option.toLowerCase()}`}
              label={humanise(option)}
              checked={draft.seniorityLevels.includes(option)}
              onChange={() =>
                onUpdate({ seniorityLevels: toggle(draft.seniorityLevels, option) })
              }
            />
          ))}
        </div>
      </fieldset>

      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <div>
          <label htmlFor="freshness" className="mb-1 block text-sm font-medium">
            Job freshness
          </label>
          <select
            id="freshness"
            value={draft.maxAgeDays}
            onChange={(event) => onUpdate({ maxAgeDays: event.target.value })}
            className="w-full rounded-md border border-input bg-input px-3 py-2 text-sm"
          >
            {FRESHNESS_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
          {errors.maxAgeDays ? (
            <p role="alert" className="mt-1 text-sm text-status-danger-label">
              {errors.maxAgeDays}
            </p>
          ) : null}
          <p className="mt-1 text-xs text-muted-safe">
            Postings older than this window are skipped. &quot;Any age&quot; is stored as
            a 100-year window, because the configuration has no &quot;ignore age&quot;
            state.
          </p>
        </div>

        <div>
          <label htmlFor="complexity-ceiling" className="mb-1 block text-sm font-medium">
            Application complexity ceiling
          </label>
          <select
            id="complexity-ceiling"
            value={draft.complexityCeiling}
            onChange={(event) => onUpdate({ complexityCeiling: event.target.value })}
            className="w-full rounded-md border border-input bg-input px-3 py-2 text-sm"
          >
            {COMPLEXITY_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
          <p className="mt-1 text-xs text-muted-safe">
            Postings above this are not considered. There is no preference here, so
            nothing is excluded on complexity.
          </p>
        </div>

        <TextField
          id="min-experience"
          label="Minimum years of experience"
          hint="Postings asking for less than this are not a problem; this is the floor you require."
          value={draft.minExperienceYears}
          error={errors.minExperienceYears}
          onChange={(event) => onUpdate({ minExperienceYears: event.target.value })}
        />
      </div>

      <div className="mb-6 flex flex-col gap-3">
        <CheckOption
          id="easy-apply-only"
          label="Only easy-apply postings"
          checked={draft.easyApplyOnly}
          onChange={(checked) => onUpdate({ easyApplyOnly: checked })}
        />
        <p className="-mt-2 text-xs text-muted-safe">
          A posting the vendor does not mark easy-apply may still be applicable; leaving
          this off keeps every posting in the list.
        </p>
        <CheckOption
          id="require-disclosed-salary"
          label="Only postings that state a salary"
          checked={draft.requireDisclosedSalary}
          onChange={(checked) => onUpdate({ requireDisclosedSalary: checked })}
        />
        <p className="-mt-2 text-xs text-muted-safe">
          Turning this on filters out every posting that never said what it pays.
        </p>
      </div>

      <div className="mb-2">
        <h3 className="text-sm font-semibold">Required technologies</h3>
        <p className="mb-2 text-sm text-secondary">
          Optional. A posting must mention these to be considered.
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const value = technology.trim();
            if (!value || draft.technologies.includes(value)) return;
            onUpdate({ technologies: [...draft.technologies, value] });
            setTechnology("");
          }}
          className="flex items-start gap-2"
        >
          <div className="flex-1">
            <TextField
              id="new-technology"
              label="Required technology"
              value={technology}
              onChange={(event) => setTechnology(event.target.value)}
            />
          </div>
          <button
            type="submit"
            className="mt-7 rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Add technology
          </button>
        </form>
        {draft.technologies.length === 0 ? (
          <p className="mt-2 rounded-lg border border-dashed border-border p-4 text-sm text-secondary">
            No required technologies.
          </p>
        ) : (
          <ul aria-label="Required technologies" className="mt-3 flex flex-wrap gap-2">
            {draft.technologies.map((entry) => (
              <li
                key={entry}
                className="flex items-center gap-2 rounded-md border border-border px-2 py-1 text-sm"
              >
                {entry}
                <button
                  type="button"
                  onClick={() =>
                    onUpdate({
                      technologies: draft.technologies.filter((item) => item !== entry),
                    })
                  }
                  className="text-xs underline underline-offset-2"
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

/**
 * `full_time` -> "Full time"; `SENIOR` -> "Senior".
 *
 * Sentence case, not Title Case: "Full Time" reads like a field name,
 * and these labels sit beside prose everywhere else in the product.
 */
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
