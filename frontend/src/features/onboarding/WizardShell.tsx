/**
 * Wizard shell.
 *
 * Step state lives in the URL (`/onboarding/:step`), so
 * back/forward is the browser's own history. The shell
 * renders the step indicator, validates on Continue, and
 * on a failed submit moves focus to the first invalid
 * control.
 */

import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "@tanstack/react-router";

import { ErrorSummary } from "./components/Field";
import { validateStep } from "./validation";
import {
  FINAL_STEP,
  STEP_LABELS,
  WIZARD_STEPS,
  type OnboardingDraft,
  type WizardStep,
} from "./types";
import type { FieldErrors } from "./validation";
import { StepCvUpload } from "./steps/StepCvUpload";
import { StepTargetRoles } from "./steps/StepTargetRoles";
import { StepLocations } from "./steps/StepLocations";
import { StepSalary } from "./steps/StepSalary";
import { StepMaxApplications } from "./steps/StepMaxApplications";
import { StepExcludedCompanies } from "./steps/StepExcludedCompanies";
import { StepAdvancedFilters } from "./steps/StepAdvancedFilters";
import { StepReview } from "./steps/StepReview";

interface WizardShellProps {
  readonly step: WizardStep;
  readonly draft: OnboardingDraft;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
  readonly onComplete: () => Promise<void>;
}

export function WizardShell({ step, draft, onUpdate, onComplete }: WizardShellProps) {
  const navigate = useNavigate();
  const [errors, setErrors] = useState<FieldErrors>({});
  const [completing, setCompleting] = useState(false);
  const [completionError, setCompletionError] = useState<string | null>(null);
  const formRef = useRef<HTMLDivElement>(null);

  // A step change is a fresh form: stale errors from the
  // previous step must not survive into it.
  useEffect(() => {
    // The review step re-validates everything the earlier steps own, and
    // does it on arrival rather than on the first click: a candidate who
    // cannot start must be told what is wrong while they are looking at
    // the review, not after pressing a button that appears dead.
    setErrors(step === FINAL_STEP ? validateStep(step, draft) : {});
    setCompletionError(null);
    // `draft` is intentionally not a dependency: re-running on every
    // keystroke would clear the errors the candidate is still fixing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step]);

  // Focus management: on a failed submit, move focus to
  // the first invalid control so a keyboard or screen
  // reader user lands on the problem, not the button.
  useEffect(() => {
    if (Object.keys(errors).length === 0) return;
    const firstInvalid = formRef.current?.querySelector<HTMLElement>(
      "[aria-invalid='true']",
    );
    firstInvalid?.focus();
  }, [errors]);

  const handleContinue = async () => {
    const stepErrors = validateStep(step, draft);
    setErrors(stepErrors);
    if (Object.keys(stepErrors).length > 0) return;
    if (step < WIZARD_STEPS.length) {
      void navigate({ to: `/onboarding/${step + 1}` });
      return;
    }
    setCompleting(true);
    setCompletionError(null);
    try {
      await onComplete();
    } catch (error) {
      setCompletionError(
        error instanceof Error ? error.message : "Your preferences could not be saved.",
      );
    } finally {
      setCompleting(false);
    }
  };

  const isLastStep = step === WIZARD_STEPS.length;

  return (
    <div>
      <StepIndicator step={step} />

      <div ref={formRef}>
        <ErrorSummary
          errors={errors}
          onFixResume={
            step === FINAL_STEP ? () => void navigate({ to: "/onboarding/1" }) : undefined
          }
        />

        {completionError ? (
          <div
            role="alert"
            className="mb-4 rounded-md border border-status-danger bg-status-danger-surface p-4 text-sm"
          >
            {completionError}
          </div>
        ) : null}

        {step === 1 ? (
          <StepCvUpload draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 2 ? (
          <StepTargetRoles draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 3 ? (
          <StepLocations draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 4 ? (
          <StepSalary draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 5 ? (
          <StepMaxApplications draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 6 ? (
          <StepExcludedCompanies draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 7 ? (
          <StepAdvancedFilters draft={draft} errors={errors} onUpdate={onUpdate} />
        ) : null}
        {step === 8 ? (
          <StepReview
            draft={draft}
            errors={errors}
            starting={completing}
            onStartSearch={() => void handleContinue()}
          />
        ) : null}
      </div>

      <div className="mt-6 flex items-center justify-between border-t border-border-subtle pt-4">
        {step > 1 ? (
          <Link
            to={`/onboarding/${step - 1}`}
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Back
          </Link>
        ) : (
          <Link
            to="/"
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Cancel
          </Link>
        )}
        {/*
          The last step carries its own primary action — "Start job
          search" — because starting a search is not the same act as
          finishing the form. Two buttons saying "continue" on one
          screen would leave the candidate guessing which one writes
          the preferences and which one starts the run.
        */}
        {isLastStep ? null : (
          <button
            type="button"
            onClick={() => void handleContinue()}
            disabled={completing}
            className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            Continue
          </button>
        )}
      </div>
    </div>
  );
}

function StepIndicator({ step }: { readonly step: WizardStep }) {
  return (
    <nav aria-label="Onboarding progress" className="mb-6">
      <ol className="flex flex-wrap gap-2">
        {WIZARD_STEPS.map((candidate) => {
          const current = candidate === step;
          const done = candidate < step;
          return (
            <li key={candidate} aria-current={current ? "step" : undefined}>
              <Link
                to={`/onboarding/${candidate}`}
                className={[
                  "flex items-center gap-2 rounded-md px-3 py-1.5 text-sm",
                  current
                    ? "bg-accent-subtle font-semibold"
                    : "text-secondary hover:bg-surface-sunken",
                ].join(" ")}
              >
                <span
                  aria-hidden="true"
                  className={[
                    "flex h-5 w-5 items-center justify-center rounded-full border text-xs",
                    done || current ? "border-accent text-accent" : "border-border",
                  ].join(" ")}
                >
                  {done ? "✓" : candidate}
                </span>
                {STEP_LABELS[candidate]}
              </Link>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
