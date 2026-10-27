/** Explicit server-backed salary, cadence, currency and job filters. */

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";

import { validSalaryFilter, type JobFilters } from "./types";

/** `jobs.status` values, in lifecycle order. */
const STATUS_OPTIONS = [
  "DISCOVERED",
  "NORMALIZED",
  "ENRICHED",
  "SCORED",
  "SHORTLISTED",
  "REJECTED",
  "APPLIED",
  "EXPIRED",
  "WITHDRAWN",
] as const;

/** The remote types an adapter may classify a posting as. */
const REMOTE_OPTIONS = ["REMOTE", "HYBRID", "ONSITE", "UNKNOWN"] as const;

/** The sources the adapters register. */
const SOURCE_OPTIONS = ["greenhouse", "lever", "ashby", "workday", "example"] as const;

const ANY = "__any__";

export interface JobFilterBarProps {
  readonly filters: JobFilters;
  readonly onChange: (patch: Partial<JobFilters>) => void;
  /**
   * The search term as typed.
   *
   * Kept separate from `filters.search` because the two are not the
   * same thing: the box shows every keystroke immediately, while the
   * *query* waits for the typing to pause. Folding them together would
   * fire one request per letter and cancel all but the first.
   */
  readonly searchText: string;
  readonly onSearchTextChange: (value: string) => void;
  /** The sources present in the loaded pages, so the list is not a guess. */
  readonly sources?: readonly string[];
  /** Whether a "clear filters" action is worth offering. */
  readonly showReset?: boolean;
  /** Clears every filter, not only the local ones. */
  readonly onReset?: () => void;
}

export function JobFilterBar({
  filters,
  onChange,
  searchText,
  onSearchTextChange,
  sources = [],
  showReset = false,
  onReset,
}: JobFilterBarProps) {
  const sourceOptions = sources.length > 0 ? sources : SOURCE_OPTIONS;

  return (
    <section aria-labelledby="jobs-filters-heading" className="mb-4">
      <h2 id="jobs-filters-heading" className="sr-only">
        Filter jobs
      </h2>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="col-span-2 sm:col-span-1">
          <label htmlFor="jobs-search" className="mb-1 block text-sm font-medium">
            Search titles and companies
          </label>
          <Input
            id="jobs-search"
            type="search"
            value={searchText}
            placeholder="Backend, Example Labs…"
            onChange={(event) => onSearchTextChange(event.target.value)}
          />
        </div>

        <div>
          <label htmlFor="jobs-status" className="mb-1 block text-sm font-medium">
            Filter by status
          </label>
          <Select
            value={filters.status === "" ? ANY : filters.status}
            onValueChange={(value) =>
              onChange({ status: value === ANY ? "" : String(value) })
            }
          >
            <SelectTrigger id="jobs-status">
              <SelectValue placeholder="All statuses" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ANY}>All statuses</SelectItem>
              {STATUS_OPTIONS.map((status) => (
                <SelectItem key={status} value={status}>
                  {humanise(status)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div>
          <label htmlFor="jobs-remote" className="mb-1 block text-sm font-medium">
            Filter by remote type
          </label>
          <Select
            value={filters.remoteType === "" ? ANY : filters.remoteType}
            onValueChange={(value) =>
              onChange({ remoteType: value === ANY ? "" : String(value) })
            }
          >
            <SelectTrigger id="jobs-remote">
              <SelectValue placeholder="Any remote type" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ANY}>Any remote type</SelectItem>
              {REMOTE_OPTIONS.map((remote) => (
                <SelectItem key={remote} value={remote}>
                  {humanise(remote)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div>
          <label htmlFor="jobs-source" className="mb-1 block text-sm font-medium">
            Filter by source
          </label>
          <Select
            value={filters.source === "" ? ANY : filters.source}
            onValueChange={(value) =>
              onChange({ source: value === ANY ? "" : String(value) })
            }
          >
            <SelectTrigger id="jobs-source">
              <SelectValue placeholder="All sources" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ANY}>All sources</SelectItem>
              {sourceOptions.map((source) => (
                <SelectItem key={source} value={source}>
                  {source}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div>
          <label htmlFor="jobs-salary-floor" className="mb-1 block text-sm font-medium">
            Minimum pay ({(filters.salaryPeriod ?? "MONTH").toLowerCase()})
          </label>
          <Input
            id="jobs-salary-floor"
            type="text"
            inputMode="decimal"
            min={0}
            value={filters.salaryFloor}
            step="any"
            aria-invalid={!validSalaryFilter(filters)}
            aria-describedby={
              !validSalaryFilter(filters) ? "salary-filter-error" : "salary-filter-help"
            }
            placeholder="e.g. 3000"
            onChange={(event) => onChange({ salaryFloor: event.target.value })}
          />
        </div>

        <label className="block text-sm font-medium">
          Salary currency
          <select
            aria-label="Salary currency"
            className="mt-1 block min-h-10 w-full rounded border border-border bg-canvas px-3"
            value={filters.salaryCurrency ?? "USD"}
            onChange={(event) => onChange({ salaryCurrency: event.target.value })}
          >
            {[
              ...new Set([
                "USD",
                "EGP",
                "EUR",
                "GBP",
                "CAD",
                "AUD",
                "SAR",
                "AED",
                filters.salaryCurrency ?? "USD",
              ]),
            ].map((currency) => (
              <option key={currency}>{currency}</option>
            ))}
          </select>
        </label>
        <details className="col-span-2 text-sm">
          <summary className="cursor-pointer font-medium">
            Advanced salary comparison
          </summary>
          <div className="mt-2 grid gap-3 sm:grid-cols-2">
            <label>
              Pay period
              <select
                aria-label="Pay period"
                className="mt-1 block min-h-10 w-full rounded border border-border bg-canvas px-3"
                value={filters.salaryPeriod ?? "MONTH"}
                onChange={(event) => onChange({ salaryPeriod: event.target.value })}
              >
                {["HOUR", "DAY", "WEEK", "MONTH", "YEAR"].map((period) => (
                  <option key={period}>{period}</option>
                ))}
              </select>
            </label>
            <label>
              Unknown salary
              <select
                aria-label="Unknown salary"
                className="mt-1 block min-h-10 w-full rounded border border-border bg-canvas px-3"
                value={filters.salaryUnknown ?? "INCLUDE_WITH_LABEL"}
                onChange={(event) => onChange({ salaryUnknown: event.target.value })}
              >
                <option value="INCLUDE_WITH_LABEL">Include and label</option>
                <option value="REVIEW">Keep for review</option>
                <option value="EXCLUDE">Exclude unknown</option>
              </select>
            </label>
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label>
              Residence country (ISO code)
              <Input
                aria-label="Residence country (ISO code)"
                placeholder="e.g. EG or DE"
                maxLength={2}
                value={filters.eligibilityCountry ?? ""}
                onChange={(event) =>
                  onChange({ eligibilityCountry: event.target.value.toUpperCase() })
                }
              />
            </label>
            <label>
              Residence evidence policy
              <select
                className="mt-1 block min-h-10 w-full rounded border border-border bg-canvas px-3"
                aria-label="Residence evidence policy"
                value={filters.eligibilityPolicy ?? "ALLOW_UNKNOWN_FOR_REVIEW"}
                onChange={(event) => onChange({ eligibilityPolicy: event.target.value })}
              >
                <option value="ALLOW_UNKNOWN_FOR_REVIEW">
                  Include unknown for review
                </option>
                <option value="STRICT_VERIFIED">Verified eligible only</option>
              </select>
            </label>
          </div>
          <p className="mt-2 text-xs">
            Remote work alone does not establish residence eligibility. Evidence expires
            after 24 hours; refresh the employer listing to verify it.
          </p>
          <p className="mt-2 text-xs">
            Hourly and daily comparisons use the posting's recorded work schedule; the
            default is 2,080 hours / 260 days per year. Gross/net differences are never
            converted.
          </p>
        </details>
        {/* The action the page's own note asks for. Offered only when
            something is applied, so a clean bar stays clean, and it
            clears every filter rather than the client-side ones alone. */}
        {showReset && onReset ? (
          <div className="flex items-end">
            <button
              type="button"
              onClick={onReset}
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-hover"
            >
              Clear filters
            </button>
          </div>
        ) : null}
      </div>

      {!validSalaryFilter(filters) ? (
        <p
          id="salary-filter-error"
          role="alert"
          className="mt-2 text-sm text-status-danger"
        >
          Enter a non-negative amount up to 1 trillion.
        </p>
      ) : null}
      <p id="salary-filter-help" className="mt-2 text-xs text-muted-safe">
        Salary and remote filters cover all saved jobs. A range overlapping your minimum
        is a possible match; undisclosed pay and unverified FX remain unknown, according
        to your selected policy.
      </p>
    </section>
  );
}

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
