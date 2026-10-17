import { useState } from "react";
import { ChevronDown, ChevronUp, Sliders, X } from "@/components/ui/icons";
import type { CampaignBriefData } from "./types";

interface CampaignBriefProps {
  brief: CampaignBriefData;
  onSaveBrief: (updated: CampaignBriefData, diffSummary: string[]) => void;
  onExclusionAdded?: (companyName: string) => void;
  isSaving?: boolean;
}

export function CampaignBrief({
  brief,
  onSaveBrief,
  onExclusionAdded,
  isSaving = false,
}: CampaignBriefProps) {
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<CampaignBriefData>(brief);
  const [newExclusion, setNewExclusion] = useState("");
  const [newRole, setNewRole] = useState("");

  const computeDiff = (current: CampaignBriefData, next: CampaignBriefData): string[] => {
    const diffs: string[] = [];
    if (JSON.stringify(current.roles) !== JSON.stringify(next.roles)) {
      diffs.push(`Roles: [${next.roles.join(", ")}]`);
    }
    if (current.remote_scope !== next.remote_scope) {
      diffs.push(`Remote: ${current.remote_scope} → ${next.remote_scope}`);
    }
    if (
      current.local_salary.amount !== next.local_salary.amount ||
      current.local_salary.currency !== next.local_salary.currency
    ) {
      diffs.push(
        `Local Salary: ${next.local_salary.currency} ${next.local_salary.amount ?? "Any"} (${next.local_salary.period}, ${next.local_salary.type})`,
      );
    }
    if (
      current.intl_salary.amount !== next.intl_salary.amount ||
      current.intl_salary.currency !== next.intl_salary.currency
    ) {
      diffs.push(
        `Intl Salary: ${next.intl_salary.currency} ${next.intl_salary.amount ?? "Any"} (${next.intl_salary.period}, ${next.intl_salary.type})`,
      );
    }
    if (
      JSON.stringify(current.excluded_companies) !==
      JSON.stringify(next.excluded_companies)
    ) {
      const added = next.excluded_companies.filter(
        (c) => !current.excluded_companies.includes(c),
      );
      if (added.length > 0) {
        diffs.push(`Excluded added: ${added.join(", ")} (unsent actions cancelled)`);
      }
    }
    if (current.mode !== next.mode) {
      diffs.push(`Mode: ${current.mode} → ${next.mode}`);
    }
    return diffs;
  };

  const handleSave = () => {
    const diffs = computeDiff(brief, form);
    onSaveBrief(form, diffs);
    setEditing(false);
  };

  const handleAddExclusion = (company: string) => {
    const trimmed = company.trim();
    if (!trimmed || form.excluded_companies.includes(trimmed)) return;
    const nextExcluded = [...form.excluded_companies, trimmed];
    setForm((f) => ({ ...f, excluded_companies: nextExcluded }));
    setNewExclusion("");
    onExclusionAdded?.(trimmed);
  };

  const handleRemoveExclusion = (company: string) => {
    setForm((f) => ({
      ...f,
      excluded_companies: f.excluded_companies.filter((c) => c !== company),
    }));
  };

  const handleAddRole = (role: string) => {
    const trimmed = role.trim();
    if (!trimmed || form.roles.includes(trimmed)) return;
    setForm((f) => ({ ...f, roles: [...f.roles, trimmed] }));
    setNewRole("");
  };

  const handleRemoveRole = (role: string) => {
    setForm((f) => ({
      ...f,
      roles: f.roles.filter((r) => r !== role),
    }));
  };

  return (
    <section
      aria-label="Campaign brief and steering"
      className="rounded-xl border border-border-subtle bg-raised shadow-xs transition-all mb-4"
    >
      {/* Header Summary Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 border-b border-border-subtle">
        <div className="flex items-center gap-2.5 min-w-0">
          <span className="flex size-7 items-center justify-center rounded-lg bg-accent/10 text-accent">
            <Sliders className="size-4" />
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-primary truncate">
                Active Campaign Brief
              </h2>
              <span className="rounded-full bg-accent-subtle px-2 py-0.5 text-[11px] font-medium text-accent">
                {brief.mode}
              </span>
            </div>
            <p className="text-xs text-secondary truncate">
              {brief.roles.join(", ") || "Any role"} ·{" "}
              {brief.locations.join(", ") || brief.remote_scope}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {!editing ? (
            <button
              type="button"
              onClick={() => {
                setForm(brief);
                setEditing(true);
                setExpanded(true);
              }}
              className="rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium text-secondary hover:bg-surface-sunken hover:text-primary transition"
            >
              Edit brief
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
            aria-label={expanded ? "Collapse campaign brief" : "Expand campaign brief"}
            className="flex items-center gap-1 rounded-lg border border-border-subtle p-1.5 text-xs text-secondary hover:bg-surface-sunken"
          >
            {expanded ? (
              <ChevronUp className="size-4" />
            ) : (
              <ChevronDown className="size-4" />
            )}
          </button>
        </div>
      </div>

      {/* Expanded Details or Edit Form */}
      {expanded ? (
        <div className="p-4 space-y-4 text-xs">
          {editing ? (
            <div className="space-y-4">
              {/* Target Roles */}
              <div>
                <label className="block font-medium text-secondary mb-1">
                  Target Roles
                </label>
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {form.roles.map((role) => (
                    <span
                      key={role}
                      className="inline-flex items-center gap-1 rounded-md bg-canvas border border-border px-2 py-1 text-xs text-primary"
                    >
                      {role}
                      <button
                        type="button"
                        onClick={() => handleRemoveRole(role)}
                        className="text-muted-safe hover:text-status-danger"
                      >
                        <X className="size-3" />
                      </button>
                    </span>
                  ))}
                </div>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={newRole}
                    onChange={(e) => setNewRole(e.target.value)}
                    placeholder="Add target role..."
                    className="flex-1 rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs outline-none focus:border-accent"
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddRole(newRole);
                      }
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => handleAddRole(newRole)}
                    className="rounded-md bg-accent px-3 py-1.5 text-white font-medium text-xs hover:brightness-95"
                  >
                    Add
                  </button>
                </div>
              </div>

              {/* Salary Tracks */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div className="p-3 rounded-lg border border-border-subtle bg-surface-sunken/40 space-y-2">
                  <span className="font-semibold text-primary block">
                    Local Salary Expectation
                  </span>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <span className="text-[11px] text-muted-safe">Currency</span>
                      <input
                        type="text"
                        value={form.local_salary.currency}
                        onChange={(e) =>
                          setForm((f) => ({
                            ...f,
                            local_salary: { ...f.local_salary, currency: e.target.value },
                          }))
                        }
                        className="w-full rounded border border-border bg-canvas px-2 py-1 text-xs"
                      />
                    </div>
                    <div>
                      <span className="text-[11px] text-muted-safe">Amount</span>
                      <input
                        type="number"
                        value={form.local_salary.amount ?? ""}
                        onChange={(e) =>
                          setForm((f) => ({
                            ...f,
                            local_salary: {
                              ...f.local_salary,
                              amount: e.target.value ? Number(e.target.value) : null,
                            },
                          }))
                        }
                        placeholder="Expected amount"
                        className="w-full rounded border border-border bg-canvas px-2 py-1 text-xs"
                      />
                    </div>
                  </div>
                  <div className="flex gap-2">
                    <select
                      value={form.local_salary.type}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          local_salary: {
                            ...f.local_salary,
                            type: e.target.value as "gross" | "net" | "unspecified",
                          },
                        }))
                      }
                      className="rounded border border-border bg-canvas px-2 py-1 text-xs text-primary"
                    >
                      <option value="gross">Gross</option>
                      <option value="net">Net</option>
                      <option value="unspecified">Unspecified</option>
                    </select>
                    <select
                      value={form.local_salary.period}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          local_salary: {
                            ...f.local_salary,
                            period: e.target.value as "YEARLY" | "MONTHLY" | "HOURLY",
                          },
                        }))
                      }
                      className="rounded border border-border bg-canvas px-2 py-1 text-xs text-primary"
                    >
                      <option value="YEARLY">Yearly</option>
                      <option value="MONTHLY">Monthly</option>
                      <option value="HOURLY">Hourly</option>
                    </select>
                  </div>
                </div>

                <div className="p-3 rounded-lg border border-border-subtle bg-surface-sunken/40 space-y-2">
                  <span className="font-semibold text-primary block">
                    International / Remote Salary
                  </span>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <span className="text-[11px] text-muted-safe">Currency</span>
                      <input
                        type="text"
                        value={form.intl_salary.currency}
                        onChange={(e) =>
                          setForm((f) => ({
                            ...f,
                            intl_salary: { ...f.intl_salary, currency: e.target.value },
                          }))
                        }
                        className="w-full rounded border border-border bg-canvas px-2 py-1 text-xs"
                      />
                    </div>
                    <div>
                      <span className="text-[11px] text-muted-safe">Amount</span>
                      <input
                        type="number"
                        value={form.intl_salary.amount ?? ""}
                        onChange={(e) =>
                          setForm((f) => ({
                            ...f,
                            intl_salary: {
                              ...f.intl_salary,
                              amount: e.target.value ? Number(e.target.value) : null,
                            },
                          }))
                        }
                        placeholder="Expected amount"
                        className="w-full rounded border border-border bg-canvas px-2 py-1 text-xs"
                      />
                    </div>
                  </div>
                  <div className="flex gap-2">
                    <select
                      value={form.intl_salary.type}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          intl_salary: {
                            ...f.intl_salary,
                            type: e.target.value as "gross" | "net" | "unspecified",
                          },
                        }))
                      }
                      className="rounded border border-border bg-canvas px-2 py-1 text-xs text-primary"
                    >
                      <option value="gross">Gross</option>
                      <option value="net">Net</option>
                      <option value="unspecified">Unspecified</option>
                    </select>
                    <select
                      value={form.intl_salary.period}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          intl_salary: {
                            ...f.intl_salary,
                            period: e.target.value as "YEARLY" | "MONTHLY" | "HOURLY",
                          },
                        }))
                      }
                      className="rounded border border-border bg-canvas px-2 py-1 text-xs text-primary"
                    >
                      <option value="YEARLY">Yearly</option>
                      <option value="MONTHLY">Monthly</option>
                      <option value="HOURLY">Hourly</option>
                    </select>
                  </div>
                </div>
              </div>

              {/* Excluded Companies */}
              <div>
                <label className="block font-medium text-secondary mb-1">
                  Excluded Companies (Adding cancels queued unsent jobs)
                </label>
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {form.excluded_companies.map((company) => (
                    <span
                      key={company}
                      className="inline-flex items-center gap-1 rounded-md bg-status-danger-surface border border-status-danger/30 px-2 py-1 text-xs text-primary"
                    >
                      {company}
                      <button
                        type="button"
                        onClick={() => handleRemoveExclusion(company)}
                        className="text-muted-safe hover:text-status-danger"
                      >
                        <X className="size-3" />
                      </button>
                    </span>
                  ))}
                </div>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={newExclusion}
                    onChange={(e) => setNewExclusion(e.target.value)}
                    placeholder="Company name to exclude..."
                    className="flex-1 rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs outline-none focus:border-accent"
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddExclusion(newExclusion);
                      }
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => handleAddExclusion(newExclusion)}
                    className="rounded-md border border-status-danger text-status-danger px-3 py-1.5 text-xs font-medium hover:bg-status-danger-surface"
                  >
                    Exclude
                  </button>
                </div>
              </div>

              {/* Mode & Budgets */}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="block text-[11px] font-medium text-secondary mb-1">
                    Application Mode
                  </label>
                  <select
                    value={form.mode}
                    onChange={(e) =>
                      setForm((f) => ({
                        ...f,
                        mode: e.target.value as CampaignBriefData["mode"],
                      }))
                    }
                    className="w-full rounded border border-border bg-canvas px-2 py-1.5 text-xs text-primary"
                  >
                    <option value="PREPARE_ONLY">Prepare Only</option>
                    <option value="REVIEW_EACH">Review Each</option>
                    <option value="BATCH_CONFIRMED">Batch Confirmed</option>
                    <option value="AUTO_APPLY_ELIGIBLE">Auto-Apply Eligible</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] font-medium text-secondary mb-1">
                    Daily Budget
                  </label>
                  <input
                    type="number"
                    value={form.daily_budget}
                    onChange={(e) =>
                      setForm((f) => ({
                        ...f,
                        daily_budget: Number(e.target.value) || 0,
                      }))
                    }
                    className="w-full rounded border border-border bg-canvas px-2 py-1.5 text-xs"
                  />
                </div>
                <div>
                  <label className="block text-[11px] font-medium text-secondary mb-1">
                    Weekly Budget
                  </label>
                  <input
                    type="number"
                    value={form.weekly_budget}
                    onChange={(e) =>
                      setForm((f) => ({
                        ...f,
                        weekly_budget: Number(e.target.value) || 0,
                      }))
                    }
                    className="w-full rounded border border-border bg-canvas px-2 py-1.5 text-xs"
                  />
                </div>
              </div>

              {/* Action Buttons */}
              <div className="flex justify-end gap-2 pt-2 border-t border-border-subtle">
                <button
                  type="button"
                  onClick={() => setEditing(false)}
                  className="rounded-lg border border-border px-3 py-1.5 text-xs font-medium text-secondary hover:bg-surface-sunken"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleSave}
                  disabled={isSaving}
                  className="rounded-lg bg-accent px-4 py-1.5 text-xs font-semibold text-white shadow-xs hover:brightness-95 disabled:opacity-50"
                >
                  {isSaving ? "Saving..." : "Save Changes"}
                </button>
              </div>
            </div>
          ) : (
            /* Read-Only Summary Display */
            <dl className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-4">
              <div>
                <dt className="text-muted-safe font-medium">Target Seniority</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  {brief.seniority_levels.join(", ") || "Any level"}
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Workplace & Eligibility</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  {brief.remote_scope.replace("_", " ")} (
                  {brief.locations.join(", ") || "Any location"})
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Local Salary Track</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  {brief.local_salary.currency}{" "}
                  {brief.local_salary.amount
                    ? brief.local_salary.amount.toLocaleString()
                    : "Unspecified"}{" "}
                  ({brief.local_salary.period}, {brief.local_salary.type})
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">International Track</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  {brief.intl_salary.currency}{" "}
                  {brief.intl_salary.amount
                    ? brief.intl_salary.amount.toLocaleString()
                    : "Unspecified"}{" "}
                  ({brief.intl_salary.period}, {brief.intl_salary.type})
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Hard Salary Floor</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  {brief.hard_salary_floor
                    ? `${brief.hard_salary_floor.currency} ${brief.hard_salary_floor.amount.toLocaleString()} (${brief.hard_salary_floor.period})`
                    : "No hard floor"}
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Excluded Companies</dt>
                <dd className="text-primary font-semibold mt-0.5 truncate">
                  {brief.excluded_companies.length > 0
                    ? brief.excluded_companies.join(", ")
                    : "None excluded"}
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Active CV</dt>
                <dd className="text-primary font-semibold mt-0.5 truncate">
                  {brief.selected_cv_label || "Primary verified CV"}
                </dd>
              </div>
              <div>
                <dt className="text-muted-safe font-medium">Budgets & Scope</dt>
                <dd className="text-primary font-semibold mt-0.5">
                  Max {brief.daily_budget}/day · {brief.authorization_scope}
                </dd>
              </div>
            </dl>
          )}
        </div>
      ) : null}
    </section>
  );
}
