/**
 * The jobs list filters (spec §39, §40).
 *
 * Five filters, and the split between them is the point. Status,
 * source and the search term are parameters the list endpoint
 * understands, so they travel in the query string and the server
 * does the narrowing. Remote type and the salary floor are not
 * parameters the endpoint has, so they are applied to the pages the
 * page already holds.
 *
 * The salary floor's rule is stated on screen rather than left to be
 * inferred: a posting that never stated a salary is **kept**, because
 * "did not say what it pays" is not "pays nothing", and a filter
 * that silently hid exactly those postings would be hiding the ones
 * a candidate most needs to see.
 */

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";

import type { JobFilters } from "./types";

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
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div>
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
            Minimum salary (posting currency)
          </label>
          <Input
            id="jobs-salary-floor"
            type="number"
            inputMode="numeric"
            min={0}
            value={filters.salaryFloor}
            placeholder="e.g. 90000"
            onChange={(event) => onChange({ salaryFloor: event.target.value })}
          />
        </div>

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

      <p className="mt-2 text-xs text-muted-safe">
        Postings with no stated salary are kept: a posting that never said what it pays is
        not below any floor.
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
