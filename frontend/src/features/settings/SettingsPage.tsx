/**
 * The settings page (spec §56).
 *
 * Every persisted search preference, editable after onboarding. The
 * page edits a *draft*: nothing is written until Save, so a candidate
 * who changes their mind mid-form is not fighting a stream of
 * writes.
 *
 * The parts that are easy to get wrong, and are therefore written out:
 *
 *  - **A save carries the version it was read at.** The backend
 *    refuses a write based on a version that has moved on, and
 *    `useSaveSettings` retries exactly once against a fresh read. A
 *    second conflict is surfaced, because two writers are genuinely
 *    disagreeing and one of them has to lose visibly.
 *  - **A refusal is shown as the backend wrote it.** The `detail`, the
 *    `rule` and the `trace_id` are all rendered. Replacing them with
 *    "something went wrong" would throw away the only information the
 *    candidate has about why their change did not save.
 *  - **A salary floor is keyed by currency *and* cadence.** `EGP/MONTH`
 *    and `EGP/YEAR` are different floors, so the form keeps both and
 *    replaces the old key rather than adding a second one for the same
 *    currency.
 *  - **Validation happens here, not only on the server.** The limit
 *    bounds the backend enforces are shown as hints and checked before
 *    the write, so an out-of-range value is a field error rather than
 *    a surprise 422.
 */

import { useEffect, useState } from "react";
import { LlmBudgetPanel } from "./LlmBudgetPanel";
import { OptionsPanel } from "./OptionsPanel";

import { PageHeader } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import {
  ApiProblem,
  type SearchSettings,
  type SettingsPayload,
  type SettingsResponse,
} from "@/lib/api";
import { StickyActionBar } from "@/components/ui/sticky-action-bar";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { sentenceCase } from "@/features/jobs/state";

import { readSystemStop, writeSystemStop, type SystemStopState } from "./system-stop";
import { useSaveSettings, useSettings } from "./queries";

/**
 * A per-cycle budget: a column in the limits grid. The overfetch
 * multiplier is not one - it is a multiplier, with its own field and
 * its own bounds - so the records below deliberately key over the
 * budgets alone.
 */
type BudgetKey = Exclude<keyof SearchSettings["limits"], "overfetch_factor">;

/** The per-cycle budgets' hard upper bounds, as `SearchLimits` enforces them. */
const LIMIT_MAXIMA: Record<BudgetKey, number> = {
  discover: 500,
  shortlist: 200,
  prepare: 100,
  submit: 50,
};

/**
 * The discovery overfetch multiplier's bounds, as `SearchLimits`
 * enforces them: `MIN_OVERFETCH_FACTOR` and `MAX_OVERFETCH_FACTOR`.
 *
 * It lives beside the limits rather than inside them because it is not
 * a budget — it is how many times the discover budget a cost-free
 * source may be asked for. A metered source keeps the plain budget
 * whatever this says, so raising it can never raise a bill.
 */
const OVERFETCH_MINIMUM = 1;
const OVERFETCH_MAXIMUM = 2;

/**
 * `overfetch_factor` is persisted inside the limits payload, and the
 * shared `SearchLimitsPayload` in `lib/api.ts` declares it.
 *
 * The read stays tolerant of a payload written before the field
 * existed — a settings document written by an older deploy has no
 * multiplier, and that reads as "no widening" rather than `NaN`.
 */

/** The multiplier a draft carries, defaulting to "no widening". */
function overfetchOf(limits: SearchSettings["limits"]): number {
  const factor = limits.overfetch_factor;
  return typeof factor === "number" && Number.isFinite(factor) ? factor : 1;
}

/** Write the multiplier back, keeping the four budgets untouched. */
function withOverfetch(
  limits: SearchSettings["limits"],
  factor: number,
): SearchSettings["limits"] {
  return Object.assign({}, limits, { overfetch_factor: factor });
}

const EMPLOYMENT_TYPES = [
  "full_time",
  "part_time",
  "contract",
  "freelance",
  "internship",
  "temporary",
  "unknown",
] as const;

const SENIORITY_LEVELS = [
  "INTERN",
  "ENTRY",
  "JUNIOR",
  "MID",
  "SENIOR",
  "STAFF",
  "PRINCIPAL",
  "LEAD",
  "DIRECTOR",
] as const;

const REMOTE_SCOPES = ["global", "country", "region", "site_only", "unknown"] as const;

const COMPLEXITY_CEILINGS = ["simple", "moderate", "complex", "unknown"] as const;

/**
 * The freshness windows the wizard offers.
 *
 * "Any age" is the one entry that is not a literal: the persisted
 * preferences have no "ignore the posting's age" state — `max_age_days`
 * is validated to be at least 1 — so "any" is stored as a hundred-year
 * window and the label says so. Inventing a `0` would be refused by
 * the backend, and quietly storing 7 would not be "any" at all.
 */
const FRESHNESS_OPTIONS = [
  { value: "1", label: "Past 24 hours" },
  { value: "3", label: "Past 3 days" },
  { value: "7", label: "Past week" },
  { value: "14", label: "Past 2 weeks" },
  { value: "30", label: "Past 30 days" },
  { value: "36500", label: "Any age (stored as a 100-year window)" },
] as const;

/** The cadence of a salary floor, as the backend's `SalaryPeriod` spells it. */
const SALARY_PERIODS = ["HOUR", "DAY", "WEEK", "MONTH", "YEAR"] as const;

/** One currency's floor: the amount as typed, and the cadence it is at. */
export interface SalaryDraft {
  readonly amount: string;
  readonly period: string;
}

/** The cadences a salary floor may be stated in. */
type SalaryPeriod = "HOUR" | "DAY" | "WEEK" | "MONTH" | "YEAR";

const ANY = "__any__";

export function SettingsPage() {
  const query = useSettings();
  const [draft, setDraft] = useState<SettingsResponse | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  // What the overfetch field is showing, verbatim. Every other budget is
  // a whole number, so re-deriving its text from `String(Number(value))`
  // loses nothing; a 1.4 factor is not, and `"1."` would collapse to
  // `"1"` mid-keystroke and swallow the decimal point.
  const [overfetchText, setOverfetchText] = useState<string | null>(null);
  const save = useSaveSettings();

  // The form edits a copy, taken once when the document first arrives.
  // Re-taking it on every render would discard the candidate's unsaved
  // edits the moment a background refetch landed.
  useEffect(() => {
    setDraft((current) => current ?? (query.data ? { ...query.data } : null));
  }, [query.data]);

  // The floor editors read from the draft rather than latching their
  // own copy: a latched copy captures the value on the first render and
  // then never sees the document, so a stored floor would render as an
  // empty field and a save would erase it.
  const egp = floorOf(draft, "EGP");
  const usd = floorOf(draft, "USD");

  const update = (patch: Partial<SettingsResponse>) =>
    setDraft((current) => (current ? { ...current, ...patch } : current));

  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    // The verbatim text has done its job the moment the value is read:
    // from here the field shows the stored number, so a failed save
    // cannot leave a half-typed "1." on screen behind an error.
    setOverfetchText(null);
    const nextErrors = validate(draft);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      // Focus the first invalid control, so a keyboard or screen
      // reader user lands on the problem rather than on Save.
      document.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
      return;
    }
    save.mutate(toPayload(draft), { onError: () => setErrors({}) });
  };

  return (
    <>
      <PageHeader
        title="Settings"
        description="Search preferences and limits. Each application requires review before submission."
      />
      <ReadinessNotice />
      <LlmBudgetPanel />
      <OptionsPanel />

      <SystemStopPanel />

      {query.isPending ? <LoadingState label="Loading your preferences" /> : null}
      {query.error ? <ErrorState error={query.error} /> : null}

      {save.error ? <SaveRefusal error={save.error} /> : null}
      {save.isSuccess && !save.error ? (
        <p
          role="status"
          className="mb-4 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
        >
          Preferences saved. The next discovery cycle uses them.
        </p>
      ) : null}

      {!query.isPending && !query.error && draft ? (
        <form
          aria-label="Search preferences"
          onSubmit={onSubmit}
          noValidate
          className="pb-20"
        >
          <StringList
            legend="Target roles"
            listName="target roles"
            hint="The roles the agent looks for. Aliases map a differently-worded posting onto one of these."
            values={draft.included_roles}
            entryLabel="Target role"
            addLabel="Add role"
            removeLabel="Remove role"
            onAdd={(value) =>
              update({ included_roles: [...draft.included_roles, value] })
            }
            onRemove={(index) =>
              update({
                included_roles: draft.included_roles.filter((_, i) => i !== index),
              })
            }
            onEdit={(index, value) =>
              update({
                included_roles: draft.included_roles.map((role, i) =>
                  i === index ? value : role,
                ),
              })
            }
          />

          <StringList
            legend="Locations"
            listName="locations"
            hint="Where you are willing to work. With a global remote scope no location is required."
            values={draft.locations}
            entryLabel="Location"
            addLabel="Add location"
            removeLabel="Remove location"
            onAdd={(value) => update({ locations: [...draft.locations, value] })}
            onRemove={(index) =>
              update({ locations: draft.locations.filter((_, i) => i !== index) })
            }
            onEdit={(index, value) =>
              update({
                locations: draft.locations.map((location, i) =>
                  i === index ? value : location,
                ),
              })
            }
          />

          <section aria-labelledby="settings-scope-heading" className="mt-6">
            <h2 id="settings-scope-heading" className="text-base font-semibold">
              How far from home
            </h2>
            <div className="mt-2 max-w-sm">
              <label
                htmlFor="settings-remote-scope"
                className="mb-1 block text-sm font-medium"
              >
                Remote scope
              </label>
              <Select
                value={draft.remote_scope}
                onValueChange={(value) => update({ remote_scope: String(value) })}
              >
                <SelectTrigger id="settings-remote-scope">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {REMOTE_SCOPES.map((scope) => (
                    <SelectItem key={scope} value={scope}>
                      {sentenceCase(scope)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <label className="mt-4 flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.include_worldwide_remote ?? true}
                onChange={(event) =>
                  update({ include_worldwide_remote: event.target.checked })
                }
              />
              <span>
                Include worldwide remote jobs from employers in any country
                <span className="block text-xs text-muted-foreground">
                  For example, a U.S. employer hiring people working from Egypt. Employer
                  headquarters do not determine where you may work; explicit residence
                  restrictions still apply.
                </span>
              </span>
            </label>
            <div className="mt-4 max-w-sm">
              <label
                htmlFor="settings-eligibility-country"
                className="mb-1 block text-sm font-medium"
              >
                Country you live in (ISO code, e.g. EG)
              </label>
              <Input
                id="settings-eligibility-country"
                value={draft.eligibility_country ?? ""}
                maxLength={2}
                placeholder="EG"
                aria-invalid={errors["eligibility-country"] ? true : undefined}
                aria-describedby={
                  errors["eligibility-country"]
                    ? "settings-eligibility-country-error"
                    : undefined
                }
                onChange={(event) => {
                  const value = event.target.value.trim().toUpperCase();
                  update({ eligibility_country: value === "" ? null : value });
                }}
              />
              {errors["eligibility-country"] ? (
                <p
                  id="settings-eligibility-country-error"
                  className="mt-1 text-sm text-status-danger-label"
                >
                  {errors["eligibility-country"]}
                </p>
              ) : null}
              <p className="mt-1 text-xs text-muted-foreground">
                Remote postings that exclude this country are dropped. Leave empty to skip
                the residence check.
              </p>
            </div>
            <div className="mt-4 max-w-sm">
              <label
                htmlFor="settings-eligibility-policy"
                className="mb-1 block text-sm font-medium"
              >
                When a posting does not say where it hires
              </label>
              <Select
                value={draft.eligibility_policy ?? "ALLOW_UNKNOWN_FOR_REVIEW"}
                onValueChange={(value) => update({ eligibility_policy: String(value) })}
              >
                <SelectTrigger id="settings-eligibility-policy">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="ALLOW_UNKNOWN_FOR_REVIEW">
                    Keep it for my review
                  </SelectItem>
                  <SelectItem value="STRICT_VERIFIED">
                    Drop it unless eligibility is verified
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>
          </section>

          <CheckboxGroup
            legend="Employment types"
            name="employment types"
            options={EMPLOYMENT_TYPES}
            selected={draft.employment_types}
            onToggle={(value) =>
              update({
                employment_types: toggle(draft.employment_types, value),
              })
            }
          />

          <CheckboxGroup
            legend="Seniority levels"
            name="seniority levels"
            options={SENIORITY_LEVELS}
            selected={draft.seniority_levels}
            onToggle={(value) =>
              update({ seniority_levels: toggle(draft.seniority_levels, value) })
            }
          />

          <section aria-labelledby="settings-salary-heading" className="mt-6">
            <h2 id="settings-salary-heading" className="text-base font-semibold">
              Salary floors
            </h2>
            <p className="mb-2 text-sm text-secondary">
              A posting below a floor is filtered out. A posting that states no salary is
              kept and labelled, because not disclosing is not disclosing nothing to pay.
            </p>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <NumberField
                id="settings-salary-egp"
                label="Minimum salary in EGP"
                value={egp.amount}
                onChange={(value) =>
                  update({ salary_floors: withFloor(draft, "EGP", value, egp.period) })
                }
              />
              <SelectField
                id="settings-salary-egp-period"
                label="EGP period"
                value={egp.period}
                options={SALARY_PERIODS.map((period) => ({
                  value: period,
                  label: period,
                }))}
                onChange={(value) =>
                  update({
                    salary_floors: withFloor(draft, "EGP", egp.amount, String(value)),
                  })
                }
              />
              <NumberField
                id="settings-salary-usd"
                label="Minimum salary in USD"
                value={usd.amount}
                onChange={(value) =>
                  update({ salary_floors: withFloor(draft, "USD", value, usd.period) })
                }
              />
              <SelectField
                id="settings-salary-usd-period"
                label="USD period"
                value={usd.period}
                options={SALARY_PERIODS.map((period) => ({
                  value: period,
                  label: period,
                }))}
                onChange={(value) =>
                  update({
                    salary_floors: withFloor(draft, "USD", usd.amount, String(value)),
                  })
                }
              />
            </div>
            <div className="mt-4 flex items-center gap-3">
              <Switch
                id="settings-require-disclosed"
                checked={draft.require_disclosed_salary}
                onCheckedChange={(checked) =>
                  update({ require_disclosed_salary: checked })
                }
              />
              <label htmlFor="settings-require-disclosed" className="text-sm font-medium">
                Only disclosed salary
              </label>
            </div>
          </section>

          <StringList
            legend="Excluded companies"
            listName="excluded companies"
            hint="Postings from these employers are filtered out of discovery."
            values={draft.excluded_companies.names}
            entryLabel="Excluded company"
            addLabel="Add excluded company"
            removeLabel="Remove excluded company"
            onAdd={(value) =>
              update({
                excluded_companies: {
                  ...draft.excluded_companies,
                  names: addName(draft.excluded_companies.names, value),
                },
              })
            }
            onRemove={(index) =>
              update({
                excluded_companies: {
                  ...draft.excluded_companies,
                  names: draft.excluded_companies.names.filter((_, i) => i !== index),
                },
              })
            }
            onEdit={(index, value) =>
              update({
                excluded_companies: {
                  ...draft.excluded_companies,
                  names: draft.excluded_companies.names.map((name, i) =>
                    i === index ? value : name,
                  ),
                },
              })
            }
          />

          <StringList
            legend="Preferred companies"
            listName="preferred companies"
            hint="Postings from these employers are ranked up, never filtered out."
            values={draft.preferred_companies.names}
            entryLabel="Preferred company"
            addLabel="Add preferred company"
            removeLabel="Remove preferred company"
            onAdd={(value) =>
              update({
                preferred_companies: {
                  ...draft.preferred_companies,
                  names: addName(draft.preferred_companies.names, value),
                },
              })
            }
            onRemove={(index) =>
              update({
                preferred_companies: {
                  ...draft.preferred_companies,
                  names: draft.preferred_companies.names.filter((_, i) => i !== index),
                },
              })
            }
            onEdit={(index, value) =>
              update({
                preferred_companies: {
                  ...draft.preferred_companies,
                  names: draft.preferred_companies.names.map((name, i) =>
                    i === index ? value : name,
                  ),
                },
              })
            }
          />

          <section aria-labelledby="settings-advanced-heading" className="mt-6">
            <h2 id="settings-advanced-heading" className="text-base font-semibold">
              Advanced filters
            </h2>
            <div className="mt-2 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <SelectField
                id="settings-max-age"
                label="Job freshness"
                value={String(draft.max_age_days)}
                options={FRESHNESS_OPTIONS.map((option) => ({
                  value: option.value,
                  label: option.label,
                }))}
                onChange={(value) => update({ max_age_days: Number(value) })}
              />
              <SelectField
                id="settings-complexity"
                label="Complexity ceiling"
                value={draft.complexity_ceiling}
                options={COMPLEXITY_CEILINGS.map((ceiling) => ({
                  value: ceiling,
                  label: sentenceCase(ceiling),
                }))}
                onChange={(value) => update({ complexity_ceiling: String(value) })}
              />
              <NumberField
                id="settings-min-experience"
                label="Minimum years of experience"
                value={String(draft.min_experience_years)}
                onChange={(value) =>
                  update({ min_experience_years: value === "" ? 0 : Number(value) })
                }
              />
            </div>
          </section>

          <StringList
            legend="Required technologies"
            listName="required technologies"
            hint="Technologies a posting must mention to be considered."
            values={draft.technologies}
            entryLabel="Required technology"
            addLabel="Add technology"
            removeLabel="Remove technology"
            onAdd={(value) => update({ technologies: [...draft.technologies, value] })}
            onRemove={(index) =>
              update({ technologies: draft.technologies.filter((_, i) => i !== index) })
            }
            onEdit={(index, value) =>
              update({
                technologies: draft.technologies.map((entry, i) =>
                  i === index ? value : entry,
                ),
              })
            }
          />

          <section aria-labelledby="settings-limits-heading" className="mt-6">
            <h2 id="settings-limits-heading" className="text-base font-semibold">
              Per-cycle limits
            </h2>
            <p className="mb-2 text-sm text-secondary">
              Caps on what one discovery cycle may do, so a run cannot run away from you.
            </p>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {(Object.keys(LIMIT_MAXIMA) as Array<BudgetKey>).map((key) => (
                <NumberField
                  key={key}
                  id={`settings-limit-${key}`}
                  label={LIMIT_LABELS[key]}
                  hint={`0–${LIMIT_MAXIMA[key]}.`}
                  value={String(draft.limits[key])}
                  error={errors[`limit-${key}`]}
                  onChange={(value) =>
                    update({
                      limits: {
                        ...draft.limits,
                        [key]: value === "" ? 0 : Number(value),
                      },
                    })
                  }
                />
              ))}
            </div>
            {/* The one limit-adjacent field that is not a budget: it asks
                the cost-free sources for more candidates, and nothing about
                the filters or the caps above changes with it. */}
            <div className="mt-4 max-w-sm">
              <NumberField
                id="settings-limit-overfetch"
                label="Discovery overfetch factor"
                hint={`${OVERFETCH_MINIMUM}–${OVERFETCH_MAXIMUM}. Cost-free job boards may be asked for this
                  multiple of the discover cap, so a cycle whose listings were mostly expired or
                  duplicated still fills your shortlist. Paid sources always use the plain cap.`}
                value={overfetchText ?? String(overfetchOf(draft.limits))}
                error={errors["limit-overfetch"]}
                min={OVERFETCH_MINIMUM}
                step={0.1}
                onChange={(value) => {
                  // Keep what was typed, and store what it parses to: a
                  // partial "1." is not a number yet, and refusing to
                  // remember it would make the field uneditable.
                  setOverfetchText(value);
                  const parsed = Number(value);
                  if (value.trim() !== "" && Number.isFinite(parsed)) {
                    update({ limits: withOverfetch(draft.limits, parsed) });
                  }
                }}
              />
            </div>
          </section>

          <section aria-labelledby="settings-linkedin-heading" className="mt-6">
            <h2 id="settings-linkedin-heading" className="text-base font-semibold">
              LinkedIn source
            </h2>
            <p className="mb-2 text-sm text-secondary">
              LinkedIn's User Agreement prohibits third-party scraping and browser
              automation. This app never touches LinkedIn on its own: job URLs you paste,
              job alerts you import, and applications you complete yourself are the only
              integrations, and the browser layer refuses LinkedIn hosts on every
              application run.
            </p>
            <p className="mb-2 text-sm text-secondary">
              If you run this app for yourself, you can turn on an automated LinkedIn
              search source by setting <code>APP_SOURCES__LINKEDIN__EMAIL</code> and{" "}
              <code>APP_SOURCES__LINKEDIN__PASSWORD</code> in the server's environment and
              restarting. Setting them is the opt-in: the source signs in and runs
              directly. That decision is yours and it is recorded against you: it violates
              LinkedIn's User Agreement, the private API it reads can change without
              notice, and the signed-in account can be restricted or banned. Use a
              separate account, never your primary one. The source is deliberately slow
              (one search at most every 30 minutes), stops calling LinkedIn entirely on a
              403/429 and never retries one, and never retries credentials LinkedIn
              rejected until you change them. A checkpoint or 2FA challenge hands off to a
              manual sign-in window (<code>POST /api/sources/linkedin/session</code>).
              Every response is validated against externalised templates before it is
              trusted.
            </p>
            <p className="text-sm text-secondary">
              Applications through LinkedIn stay manual even with the source on, and the
              egress block on LinkedIn hosts still holds for every application run.
            </p>
          </section>

          <StickyActionBar className="-mx-4 sm:-mx-6 lg:-mx-8 px-4 sm:px-6 lg:px-8">
            <div className="flex items-center gap-3">
              <button
                type="submit"
                disabled={save.isPending}
                className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
              >
                {save.isPending ? "Saving…" : "Save preferences"}
              </button>
              {Object.keys(errors).length > 0 ? (
                // The count, not the messages: each message is already
                // rendered beside its own field, and repeating them here
                // would make every failed save announce itself twice.
                <p role="alert" className="text-sm text-status-danger-label">
                  {`${Object.keys(errors).length} field(s) need attention before this can be saved.`}
                </p>
              ) : null}
            </div>
          </StickyActionBar>
        </form>
      ) : null}
    </>
  );
}

const LIMIT_LABELS: Record<BudgetKey, string> = {
  discover: "Jobs to discover per cycle",
  shortlist: "Jobs to shortlist per cycle",
  prepare: "Applications to prepare per cycle",
  submit: "Applications to submit per cycle",
};

/**
 * A list of strings: an entry field, an Add button, and one labelled
 * control per value.
 *
 * The per-value controls are real inputs rather than text nodes
 * because a name is part of the configuration and editing one in place
 * is the common case.
 */
function StringList({
  legend,
  listName,
  hint,
  values,
  entryLabel,
  addLabel,
  removeLabel,
  onAdd,
  onRemove,
  onEdit,
}: {
  readonly legend: string;
  readonly listName: string;
  readonly hint?: string;
  readonly values: readonly string[];
  readonly entryLabel: string;
  readonly addLabel: string;
  readonly removeLabel: string;
  readonly onAdd: (value: string) => void;
  readonly onRemove: (index: number) => void;
  readonly onEdit: (index: number, value: string) => void;
}) {
  const [entry, setEntry] = useState("");
  const id = `settings-list-${listName.replace(/\s+/g, "-")}`;

  return (
    <section aria-labelledby={`${id}-heading`} className="mt-6">
      <h2 id={`${id}-heading`} className="text-base font-semibold">
        {legend}
      </h2>
      {hint ? <p className="mb-2 text-sm text-secondary">{hint}</p> : null}
      {/* Bounded width: a full-page text field with its button
          1000px away is technically a form and practically a puzzle. */}
      <div className="flex max-w-2xl items-end gap-2">
        <div className="flex-1">
          <label htmlFor={`${id}-entry`} className="mb-1 block text-sm font-medium">
            {entryLabel}
          </label>
          <Input
            id={`${id}-entry`}
            value={entry}
            onChange={(event) => setEntry(event.target.value)}
          />
        </div>
        <button
          type="button"
          onClick={() => {
            const value = entry.trim();
            if (!value) return;
            onAdd(value);
            setEntry("");
          }}
          className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-sunken"
        >
          {addLabel}
        </button>
      </div>
      {values.length === 0 ? (
        <p className="mt-2 text-sm text-secondary">{`No ${listName} yet.`}</p>
      ) : (
        <ul aria-label={listName} className="mt-3 flex flex-col gap-2">
          {values.map((value, index) => (
            <li key={`${value}-${index}`} className="flex max-w-2xl items-end gap-2">
              <div className="flex-1">
                <label
                  htmlFor={`${id}-${index}`}
                  className="mb-1 block text-sm font-medium"
                >
                  {`${entryLabel} ${index + 1}`}
                </label>
                <Input
                  id={`${id}-${index}`}
                  value={value}
                  onChange={(event) => onEdit(index, event.target.value)}
                />
              </div>
              <button
                type="button"
                onClick={() => onRemove(index)}
                className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-sunken"
              >
                {removeLabel}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** A group of checkboxes inside a real fieldset, so the legend names them. */
function CheckboxGroup({
  legend,
  name,
  options,
  selected,
  onToggle,
}: {
  readonly legend: string;
  readonly name: string;
  readonly options: readonly string[];
  readonly selected: readonly string[];
  readonly onToggle: (value: string) => void;
}) {
  const id = `settings-group-${name.replace(/\s+/g, "-")}`;
  return (
    <fieldset aria-labelledby={`${id}-legend`} className="mt-6">
      <legend id={`${id}-legend`} className="text-base font-semibold">
        {legend}
      </legend>
      <div className="mt-2 flex flex-wrap gap-x-6 gap-y-2">
        {options.map((option) => {
          const optionId = `${id}-${option.toLowerCase()}`;
          return (
            <div key={option} className="flex items-center gap-2">
              <input
                type="checkbox"
                id={optionId}
                checked={selected.includes(option)}
                onChange={() => onToggle(option)}
              />
              <label htmlFor={optionId} className="text-sm">
                {sentenceCase(option)}
              </label>
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}

/**
 * The instant kill switch's control.
 *
 * The switch is a *separate* control from the preferences form, and
 * deliberately not a field of it: a stop is not a preference saved with
 * the rest, it is a switch that answers "may anything be submitted at
 * all", and it must be flippable while an edit of the document is still
 * unsaved. Turning it on takes effect on the next attempt rather than the
 * next save, which is the whole point of the feature.
 *
 * The state is read once on mount and after every write rather than
 * polled or subscribed: it is small, it changes when this page or the
 * deployment changes it, and a poll would be a second source of truth.
 * The turn-off is disabled while the write is in flight, so a stuck
 * request cannot leave the switch claiming a state the server has not
 * confirmed.
 */
function SystemStopPanel() {
  const [state, setState] = useState<SystemStopState | null>(null);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<Error | null>(null);

  useEffect(() => {
    let live = true;
    readSystemStop()
      .then((next) => {
        if (live) setState(next);
      })
      .catch((cause: unknown) => {
        if (live) {
          setFailure(
            cause instanceof Error
              ? cause
              : new Error("The stop state could not be read."),
          );
        }
      });
    return () => {
      live = false;
    };
  }, []);

  const toggle = async (next: boolean) => {
    setPending(true);
    setFailure(null);
    try {
      setState(await writeSystemStop(next));
    } catch (cause) {
      setFailure(
        cause instanceof Error
          ? cause
          : new Error("The stop state could not be changed."),
      );
    } finally {
      setPending(false);
    }
  };

  const stopped = state?.stopped ?? false;
  const byOperator = state?.trigger === "stop_file";

  return (
    <section aria-labelledby="system-stop-heading" className="mb-6">
      <h2 id="system-stop-heading" className="text-base font-semibold">
        Instant stop
      </h2>
      <div className="mt-2 flex items-center gap-3">
        <Switch
          id="system-stop"
          checked={stopped}
          disabled={pending || state === null}
          onCheckedChange={(value) => void toggle(value)}
        />
        <label htmlFor="system-stop" className="text-sm">
          Stop every application attempt
        </label>
      </div>
      <p className="mt-1 text-xs text-muted-safe">
        A stop is checked fresh before every attempt: a new application, a queued run and
        a submit each ask before they act. Nothing is submitted while it is on.
      </p>
      {stopped ? (
        <div
          role="alert"
          className="mt-3 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
        >
          <p className="font-semibold">Applications are stopped</p>
          <p className="mt-1">
            {byOperator
              ? "Your deployment's stop file is in place, so only removing that file clears this one. Turning this switch off does not remove it."
              : "You turned this on, so nothing will be submitted until you turn it off. Every attempt is refused with the reason recorded."}
          </p>
        </div>
      ) : null}
      {failure ? (
        <div
          role="alert"
          className="mt-3 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
        >
          <p className="font-semibold">The stop state could not be changed</p>
          <p className="mt-1">{failure.message}</p>
        </div>
      ) : null}
    </section>
  );
}

function NumberField({
  id,
  label,
  value,
  hint,
  error,
  onChange,
  min = 0,
  step,
}: {
  readonly id: string;
  readonly label: string;
  readonly value: string;
  readonly hint?: string;
  readonly error?: string;
  readonly onChange: (value: string) => void;
  /** The smallest value the control accepts. `0` suits a budget. */
  readonly min?: number;
  /** The increment the control steps by; the browser default is 1. */
  readonly step?: number;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      {hint ? (
        <p id={hintId} className="mb-1 text-xs text-muted-safe">
          {hint}
        </p>
      ) : null}
      <Input
        id={id}
        type="number"
        inputMode="numeric"
        min={min}
        step={step}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
        onChange={(event) => onChange(event.target.value)}
      />
      {/* Not a second live region: the form's error summary is the one
          alert, so a screen reader is interrupted once per failed save
          rather than once per bad field. */}
      {error ? (
        <p id={errorId} className="mt-1 text-sm text-status-danger-label">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function SelectField({
  id,
  label,
  value,
  options,
  onChange,
}: {
  readonly id: string;
  readonly label: string;
  readonly value: string;
  readonly options: ReadonlyArray<{ value: string; label: string }>;
  onChange: (value: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      <Select
        value={value === "" ? ANY : value}
        onValueChange={(next) => onChange(String(next))}
      >
        <SelectTrigger id={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {value === "" ? <SelectItem value={ANY}>Not set</SelectItem> : null}
          {options.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** The cadence an unset floor defaults to for each currency. */
const DEFAULT_PERIOD: Record<string, SalaryPeriod> = { EGP: "MONTH", USD: "YEAR" };

/** The salary floor stored for one currency, split into amount and cadence. */
export function floorOf(draft: SearchSettings | null, currency: string): SalaryDraft {
  const floors = draft?.salary_floors ?? {};
  const key = Object.keys(floors).find((candidate) =>
    candidate.startsWith(`${currency}/`),
  );
  if (key === undefined) {
    return { amount: "", period: DEFAULT_PERIOD[currency] ?? "YEAR" };
  }
  return { amount: String(floors[key]), period: key.slice(currency.length + 1) };
}

/**
 * The floors with one currency's floor set to `amount` at `period`.
 *
 * Every key for the currency is replaced, not merged: a changed cadence
 * is a *different key*, so keeping the old one would leave one currency
 * with two floors — a contradiction rather than a preference. An empty
 * amount removes the floor entirely rather than storing a zero, because
 * "no floor" and "a floor of zero" are different intentions.
 */
export function withFloor(
  draft: SearchSettings,
  currency: string,
  amount: string,
  period: string,
): Record<string, number> {
  const kept = Object.fromEntries(
    Object.entries(draft.salary_floors).filter(
      ([key]) => !key.startsWith(`${currency}/`),
    ),
  );
  const parsed = Number(amount);
  if (amount.trim() === "" || !Number.isFinite(parsed) || parsed < 0) return kept;
  return { ...kept, [`${currency}/${period}`]: parsed };
}

/**
 * The draft as the payload the API parses.
 *
 * The stored floors are already in the draft's own key format, so this
 * is the document minus its version: no re-keying here, and therefore
 * no second place where the key format could be got wrong.
 */
export function toPayload(draft: SettingsResponse): SettingsPayload {
  const { version, ...preferences } = draft;
  return { ...preferences, version };
}

/** The bounds the backend enforces, checked here so the write never surprises. */
export function validate(draft: SettingsResponse): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const [key, maximum] of Object.entries(LIMIT_MAXIMA) as Array<
    [BudgetKey, number]
  >) {
    const value = draft.limits[key];
    if (!Number.isInteger(value) || value < 0) {
      errors[`limit-${key}`] =
        `${LIMIT_LABELS[key]} must be a whole number of 0 or more.`;
    } else if (value > maximum) {
      errors[`limit-${key}`] = `At most ${maximum}.`;
    }
  }
  if (draft.max_age_days < 1) {
    errors["max-age"] = "Job freshness must be at least one day.";
  }
  if (!Number.isInteger(draft.min_experience_years) || draft.min_experience_years < 0) {
    errors["min-experience"] =
      "Minimum years of experience must be a whole number of 0 or more.";
  }
  // Two letters or nothing: the backend accepts a full ISO alpha-2 code
  // or null, and a partial code is a field error, not a surprise 422.
  if (
    draft.eligibility_country != null &&
    !/^[A-Z]{2}$/.test(draft.eligibility_country)
  ) {
    errors["eligibility-country"] = "A country code is exactly two letters (e.g. EG).";
  }
  // A multiplier, not a budget: it may carry a fraction, it may not go
  // below 1 (that would ask for fewer postings than the discover cap
  // the candidate set) and it may not go above the backend's ceiling.
  const overfetch = overfetchOf(draft.limits);
  if (!Number.isFinite(overfetch) || overfetch < OVERFETCH_MINIMUM) {
    errors["limit-overfetch"] = "Discovery overfetch must be at least 1 (no widening).";
  } else if (overfetch > OVERFETCH_MAXIMUM) {
    errors["limit-overfetch"] = `At most ${OVERFETCH_MAXIMUM}.`;
  }
  return errors;
}

/** Add a value if it is not already in the list; never a duplicate. */
function addName(names: readonly string[], value: string): string[] {
  return names.includes(value) ? [...names] : [...names, value];
}

function toggle(values: readonly string[], value: string): string[] {
  return values.includes(value)
    ? values.filter((entry) => entry !== value)
    : [...values, value];
}

/** A refusal to save, with the rule and the trace id the backend sent. */
function SaveRefusal({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  const isConflict = problem?.status === 409;
  return (
    <div
      role="alert"
      className="mb-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">
        {problem?.isBlocked
          ? "Blocked by policy"
          : isConflict
            ? "Someone else changed these preferences"
            : "Your preferences were not saved"}
      </p>
      <p className="mt-1">
        {problem?.message ??
          (error instanceof Error ? error.message : "Your preferences were not saved.")}
      </p>
      {isConflict ? (
        <p className="mt-1 text-xs text-muted-safe">
          Two writers disagreed about these preferences. Reload to see what is stored now;
          your unsaved edit is still on this page.
        </p>
      ) : null}
      {problem?.rule ? (
        <p className="mt-1 text-xs text-muted-safe">
          Rule: <code>{problem.rule}</code>
        </p>
      ) : null}
      {problem?.traceId ? (
        <p className="mt-1 text-xs text-muted-safe">
          Trace: <code>{problem.traceId}</code>
        </p>
      ) : null}
    </div>
  );
}
