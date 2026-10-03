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
  }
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
