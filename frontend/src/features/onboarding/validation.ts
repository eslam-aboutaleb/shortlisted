/**
 * Per-step validation for the onboarding wizard.
 *
 * Pure functions: given a step and the draft, they return the
 * field errors keyed by the id of the offending control. The
 * shell turns a non-empty result into `aria-invalid` fields,
 * an error summary, and focus on the first invalid control.
 */

import { parseWholeNumber } from "./seed";
import type { OnboardingDraft, WizardStep } from "./types";

/** Field errors, keyed by the control id they belong to. */
export type FieldErrors = Record<string, string>;

export function validateStep(step: WizardStep, draft: OnboardingDraft): FieldErrors {
  switch (step) {
    case 1:
      return validateCvUpload(draft);
    case 2:
      return validateTargetRoles(draft);
  }
}

/**
 * Everything a run writes, checked before it is written. The fast path
 * asks for only CV and roles, but starting the search persists the whole
 * draft - including any preference the candidate (or a legacy draft)
 * set - so a field the preferences page would refuse must not reach the
 * settings write either.
 */
export function validateAll(draft: OnboardingDraft): FieldErrors {
  return {
    ...validateCvUpload(draft),
    ...validateTargetRoles(draft),
    ...validateLocations(draft),
    ...validateSalary(draft),
    ...validateLimits(draft),
    ...validateExcludedCompanies(draft),
    ...validateAdvancedFilters(draft),
  };
}

/**
 * A company list may be empty — exclusions and preferences are both
 * optional — but no entry may be blank, and a company cannot be both
 * excluded and preferred: the two filters would disagree about the
 * same posting with no way to say which wins.
 */
export function validateExcludedCompanies(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  draft.excludedCompanies.forEach((company, index) => {
    if (!company.trim()) {
      errors[`excluded-company-${index}`] = "A company name cannot be blank.";
    }
  });
  draft.preferredCompanies.forEach((company, index) => {
    if (!company.trim()) {
      errors[`preferred-company-${index}`] = "A company name cannot be blank.";
    }
  });
  const both = draft.excludedCompanies
    .map((company) => company.trim().toLowerCase())
    .filter((company) =>
      draft.preferredCompanies.some((other) => other.trim().toLowerCase() === company),
    );
  if (both.length > 0) {
    errors.companies = `A company cannot be both excluded and preferred: ${[...new Set(both)].join(", ")}.`;
  }
  if (draft.companyMatchMode === "regex") {
    for (const company of [...draft.excludedCompanies, ...draft.preferredCompanies]) {
      try {
        new RegExp(company);
      } catch {
        errors.companyMatchMode = `Not a valid regular expression: ${company}.`;
        break;
      }
    }
  }
  return errors;
}

/**
 * The advanced filters are all optional, so this step validates only
 * the two fields the backend's types constrain: the freshness window
 * (at least a day) and the experience floor (a whole number).
 */
export function validateAdvancedFilters(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  const maxAge = parseWholeNumber(draft.maxAgeDays);
  if (maxAge === null || maxAge < 1) {
    errors.maxAgeDays = "Enter a whole number of days, 1 or more.";
  }
  const years = parseWholeNumber(draft.minExperienceYears);
  if (years === null) {
    errors.minExperienceYears = "Enter a whole number of 0 or more.";
  }
  return errors;
}

function validateCvUpload(draft: OnboardingDraft): FieldErrors {
  return draft.resumeId ? {} : { resume: "Upload your CV to continue." };
}

export function validateTargetRoles(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  if (draft.includedRoles.length === 0) {
    errors.roles = "Add at least one target role.";
  }
  draft.includedRoles.forEach((role, index) => {
    if (!role.trim()) {
      errors[`role-${index}`] = "A target role cannot be blank.";
    }
  });
  for (const [alias, label] of Object.entries(draft.roleAliases)) {
    if (!alias.trim() || !label.trim()) {
      errors.roleAliases = "Every alias and its preferred label must be non-blank.";
      break;
    }
  }
  return errors;
}

/**
 * Locations are optional: no locations means the search runs everywhere
 * (`search_matrix`), and an unspecified remote scope keeps every posting
 * that said nothing about remote work. What is still refused is a
 * location that says nothing.
 */
export function validateLocations(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  draft.locations.forEach((location, index) => {
    if (!location.trim()) {
      errors[`location-${index}`] = "A location cannot be blank.";
    }
  });
  return errors;
}

/**
 * Salary expectations are optional: no floor keeps postings that never
 * stated a pay, which is a deliberate choice, not a missing answer. A
 * half-typed amount is still refused rather than silently dropped.
 */
export function validateSalary(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  const egp = parseWholeNumber(draft.salaryEgp.amount);
  const usd = parseWholeNumber(draft.salaryUsd.amount);
  if (draft.salaryEgp.amount.trim() !== "" && egp === null) {
    errors["salary-egp"] = "Enter a whole number of 0 or more.";
  }
  if (draft.salaryUsd.amount.trim() !== "" && usd === null) {
    errors["salary-usd"] = "Enter a whole number of 0 or more.";
  }
  return errors;
}

const LIMIT_MAXIMA: Record<keyof OnboardingDraft["limits"], number> = {
  discover: 500,
  shortlist: 200,
  prepare: 100,
  submit: 50,
};

export function validateLimits(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  for (const [key, maximum] of Object.entries(LIMIT_MAXIMA) as Array<
    [keyof OnboardingDraft["limits"], number]
  >) {
    const raw = draft.limits[key];
    const value = parseWholeNumber(raw);
    if (value === null) {
      errors[`limit-${key}`] = "Enter a whole number of 0 or more.";
      continue;
    }
    if (value > maximum) {
      errors[`limit-${key}`] = `At most ${maximum}.`;
    }
  }
  return errors;
}
