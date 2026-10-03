/**
 * Wizard step 2 — target roles (sub-plan 2.6.3).
 *
 * Roles are free-form strings; each role carries generated
 * alias suggestions that the candidate can override. The
 * suggestions are static seed data until the role taxonomy
 * lands in Session 6, and the UI says so wherever they
 * appear.
 */

import { useState } from "react";

import { generateRoleAliases } from "../seed";
import { TextField } from "../components/Field";
import type { OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface StepTargetRolesProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

export function StepTargetRoles({ draft, errors, onUpdate }: StepTargetRolesProps) {
  const [newRole, setNewRole] = useState("");

  const addRole = () => {
    const role = newRole.trim();
    setNewRole("");
    if (!role || draft.includedRoles.includes(role)) return;
    const roleAliases = { ...draft.roleAliases };
    for (const alias of generateRoleAliases(role)) {
      roleAliases[alias] = role;
    }
    onUpdate({
      includedRoles: [...draft.includedRoles, role],
      roleAliases,
    });
  };

  const removeRole = (index: number) => {
    const role = draft.includedRoles[index];
    const roleAliases = Object.fromEntries(
      Object.entries(draft.roleAliases).filter(([, label]) => label !== role),
    );
    onUpdate({
      includedRoles: draft.includedRoles.filter((_, i) => i !== index),
      roleAliases,
    });
  };

  const updateRole = (index: number, value: string) => {
    const previous = draft.includedRoles[index];
    if (previous === undefined) return;
    const roleAliases = Object.fromEntries(
      Object.entries(draft.roleAliases).map(([alias, label]) => [
        alias,
        label === previous ? value : label,
      ]),
    );
    onUpdate({
      includedRoles: draft.includedRoles.map((role, i) => (i === index ? value : role)),
      roleAliases,
    });
  };

  const updateAlias = (roleIndex: number, aliasIndex: number, value: string) => {
    const role = draft.includedRoles[roleIndex];
    if (role === undefined) return;
    const aliases = aliasesForRole(role, draft.roleAliases);
    const previous = aliases[aliasIndex];
    if (previous === undefined) return;
    const roleAliases = { ...draft.roleAliases };
    delete roleAliases[previous];
    const trimmed = value.trim();
    if (trimmed) {
      roleAliases[trimmed] = role;
    }
    onUpdate({ roleAliases });
  };

  const addAlias = (roleIndex: number) => {
    const role = draft.includedRoles[roleIndex];
    if (role === undefined) return;
    let candidate = "custom alias";
    let suffix = 2;
    while (draft.roleAliases[candidate] !== undefined) {
      candidate = `custom alias ${suffix}`;
      suffix += 1;
    }
    onUpdate({
      roleAliases: { ...draft.roleAliases, [candidate]: role },
    });
  };

  return (
    <section aria-labelledby="step-roles-heading">
      <h2 id="step-roles-heading" className="mb-1 text-lg font-semibold">
        What roles are you targeting?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Add the roles you want the agent to look for. Each role gets alias suggestions so
        a posting worded differently still matches.
      </p>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          addRole();
        }}
        className="mb-4"
      >
        <TextField
          id="new-role"
          label="Target role"
          hint="For example: Frontend Engineer"
          value={newRole}
          onChange={(event) => setNewRole(event.target.value)}
          error={errors.roles}
        />
        <button
          type="submit"
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
        >
          Add role
        </button>
      </form>

      {draft.includedRoles.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-secondary">
          No target roles yet.
        </p>
      ) : (
        <ul className="flex flex-col gap-3" data-testid="role-list">
          {draft.includedRoles.map((role, roleIndex) => (
            <li
              key={`${role}-${roleIndex}`}
              className="rounded-lg border border-border-subtle p-4"
            >
              <TextField
                id={`role-${roleIndex}`}
                label={`Role ${roleIndex + 1}`}
                value={role}
                error={errors[`role-${roleIndex}`]}
                onChange={(event) => updateRole(roleIndex, event.target.value)}
              />
              <div className="mt-2 flex items-center justify-between">
                <p className="text-xs text-muted-safe">
                  Alias suggestions are seed data — static until the role taxonomy lands
                  (Session 6). Override any of them.
                </p>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => addAlias(roleIndex)}
                    className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-sunken"
                  >
                    Add alias
                  </button>
                  <button
                    type="button"
                    onClick={() => removeRole(roleIndex)}
                    className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-sunken"
                  >
                    Remove
                  </button>
                </div>
              </div>
              <ul className="mt-2 flex flex-col gap-2">
                {aliasesForRole(role, draft.roleAliases).map((alias, aliasIndex) => (
                  <li key={`${alias}-${aliasIndex}`}>
                    <TextField
                      id={`alias-${roleIndex}-${aliasIndex}`}
                      label={`Alias ${aliasIndex + 1} for ${role}`}
                      value={alias}
                      onChange={(event) =>
                        updateAlias(roleIndex, aliasIndex, event.target.value)
                      }
                    />
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}

      {errors.roleAliases ? (
        <p role="alert" className="mt-2 text-sm text-status-danger-label">
          {errors.roleAliases}
        </p>
      ) : null}
    </section>
  );
}

/** The aliases whose preferred label is this role, in map order. */
export function aliasesForRole(
  role: string,
  roleAliases: Record<string, string>,
): string[] {
  return Object.entries(roleAliases)
    .filter(([, label]) => label === role)
    .map(([alias]) => alias);
}
