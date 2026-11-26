/**
 * Wizard step 2 — describe the work you want.
 *
 * The fast path's second essential action: one free-text description of
 * the desired work. "Use this description" turns it into a target role
 * (with the same seed alias suggestions the structured editor uses), so
 * the candidate is two actions from a search — CV, then this. The
 * structured editor below it is the optional correction, not a second
 * requirement: it exists for tightening roles and aliases, and nothing
 * in it has to be touched before starting.
 */

import { useState } from "react";

import { generateRoleAliases } from "../seed";
import { TextAreaField } from "../components/Field";
import { StepTargetRoles } from "./StepTargetRoles";
import type { OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface StepDescribeRoleProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

export function StepDescribeRole({ draft, errors, onUpdate }: StepDescribeRoleProps) {
  const [description, setDescription] = useState("");

  const applyDescription = () => {
    const role = description.trim();
    if (!role) return;
    setDescription("");
    if (draft.includedRoles.includes(role)) return;
    const roleAliases = { ...draft.roleAliases };
    for (const alias of generateRoleAliases(role)) {
      roleAliases[alias] = role;
    }
    onUpdate({
      includedRoles: [...draft.includedRoles, role],
      roleAliases,
    });
  };

  return (
    <section aria-labelledby="step-describe-heading">
      <h2 id="step-describe-heading" className="mb-1 text-lg font-semibold">
        Describe the work you want
      </h2>
      <p className="mb-4 text-sm text-secondary">
        One sentence is enough — for example, "remote AI engineer". It becomes the target
        role your first search runs with, and you can correct it below or change it later
        in Settings.
      </p>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          applyDescription();
        }}
        className="mb-6"
      >
        <TextAreaField
          id="role-description"
          label="Desired work"
          hint='For example: "remote AI engineer", "backend developer in Cairo", "junior data analyst".'
          value={description}
          rows={2}
          onChange={(event) => setDescription(event.target.value)}
        />
        <button
          type="submit"
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
        >
          Use this description
        </button>
      </form>

      <details className="mb-2 rounded-lg border border-border-subtle p-4">
        <summary className="cursor-pointer text-sm font-medium">
          Fine-tune roles and aliases (optional)
        </summary>
        <p className="mt-2 mb-4 text-xs text-muted-safe">
          The structured editor: rename the role the description added, adjust the alias
          suggestions, or add more roles. Nothing here is required before starting.
        </p>
        <StepTargetRoles draft={draft} errors={errors} onUpdate={onUpdate} />
      </details>
    </section>
  );
}
