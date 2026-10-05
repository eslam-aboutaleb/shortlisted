/**
 * Per-step validation for the onboarding wizard (sub-plan 2.6.4).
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
    case 3:
      return validateLocations(draft);
    case 4:
      return validateSalary(draft);
    case 5:
      return validateLimits(draft);
    case 6:
      return validateExcludedCompanies(draft);
    case 7:
      return validateAdvancedFilters(draft);
    case 8:
      return validateReview(draft);
  }
}

/**
 * A company list may be empty — exclusions and preferences are both
 * optional — but no entry may be blank, and a company cannot be both
 * excluded and preferred: the two filters would disagree about the
 * same posting with no way to say which wins.
 */
function validateExcludedCompanies(draft: OnboardingDraft): FieldErrors {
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
function validateAdvancedFilters(draft: OnboardingDraft): FieldErrors {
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

/**
 * The review step re-checks everything the earlier steps own, so a
 * candidate cannot reach the end with a field the earlier steps would
 * have refused. The earlier answers are still on screen behind it.
 */
function validateReview(draft: OnboardingDraft): FieldErrors {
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

function validateCvUpload(draft: OnboardingDraft): FieldErrors {
  return draft.resumeId ? {} : { resume: "Upload your CV to continue." };
}

function validateTargetRoles(draft: OnboardingDraft): FieldErrors {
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

function validateLocations(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  if (draft.remoteScope !== "global" && draft.locations.length === 0) {
    errors.locations = "Add at least one location, or choose a global scope.";
  }
  draft.locations.forEach((location, index) => {
    if (!location.trim()) {
      errors[`location-${index}`] = "A location cannot be blank.";
    }
  });
  return errors;
}

function validateSalary(draft: OnboardingDraft): FieldErrors {
  const errors: FieldErrors = {};
  const egp = parseWholeNumber(draft.salaryEgp.amount);
  const usd = parseWholeNumber(draft.salaryUsd.amount);
  if (egp === null && usd === null) {
    errors.salary = "Enter at least one salary expectation (EGP or USD).";
  }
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

function validateLimits(draft: OnboardingDraft): FieldErrors {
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
