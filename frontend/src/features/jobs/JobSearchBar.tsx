/**
 * The job-search bar: a free-text box plus the filters that refine it.
 *
 * The box is the search. What the candidate types - "AI engineer remote in
 * europe" - is read by the model into the filters it names, and those
 * filters then fill the controls beside it, so the box never searches for
 * something the candidate cannot see. Typing into the controls directly and
 * skipping the box works exactly the same way.
 *
 * Two rules keep the box honest:
 *
 *  - **The candidate's own fields win.** A parse fills the filters the box
 *    names, never the ones the candidate already typed into - otherwise
 *    rephrasing a search would quietly discard an edit.
 *  - **Nothing the model named is invented.** A field the box says nothing
 *    about stays empty, and an empty field sends no override at all: the
 *    saved preference stands. A search box that silently widens or narrows
 *    the saved search is worse than one that does nothing.
 */

import { useState, type FormEvent } from "react";

import { Input } from "@/components/ui/input";
import { ApiProblem, api, type SearchOverrides } from "@/lib/api";
import { SelectField, TextField } from "@/features/onboarding/components/Field";

/** The arrangements, in the vocabulary the API accepts. */
const WORKPLACES = [
  { value: "", label: "Any" },
  { value: "REMOTE", label: "Remote" },
  { value: "HYBRID", label: "Hybrid" },
  { value: "ONSITE", label: "On-site" },
] as const;

const SENIORITIES = [
  { value: "", label: "Any level" },
  { value: "INTERN", label: "Intern" },
  { value: "ENTRY", label: "Entry" },
  { value: "JUNIOR", label: "Junior" },
  { value: "MID", label: "Mid" },
  { value: "SENIOR", label: "Senior" },
  { value: "STAFF", label: "Staff" },
  { value: "PRINCIPAL", label: "Principal" },
  { value: "LEAD", label: "Lead" },
  { value: "DIRECTOR", label: "Director" },
  { value: "EXECUTIVE", label: "Executive" },
] as const;

/**
 * The engagement kinds, in the vocabulary the API accepts. Unlike the
 * arrangements and levels above, the search's own vocabulary spells
 * these out in lower case, so the value is the word rather than the
 * constant.
 */
const EMPLOYMENT = [
  { value: "", label: "Any type" },
  { value: "full_time", label: "Full-time" },
  { value: "part_time", label: "Part-time" },
  { value: "contract", label: "Contract" },
  { value: "freelance", label: "Freelance" },
  { value: "temporary", label: "Temporary" },
  { value: "internship", label: "Internship" },
] as const;

export interface JobSearchBarProps {
  /** Run the search with the filters the bar collected. */
  readonly onSearch: (overrides: SearchOverrides) => void;
  /** True while a search this bar started is in flight. */
  readonly isSearching: boolean;
}

interface Filters {
  role: string;
  location: string;
  workplace: string;
  seniority: string;
  employment: string;
}

const EMPTY_FILTERS: Filters = {
  role: "",
  location: "",
  workplace: "",
  seniority: "",
  employment: "",
};

/**
 * What the box last understood, for the one-line acknowledgement
 * under it. `parsing` and `unparsed` are the two states a candidate
 * needs to see: a search that "did nothing" with no explanation reads
 * as a broken one.
 */
type ParseState =
  | { readonly kind: "idle" }
  | { readonly kind: "parsing" }
  | { readonly kind: "understood"; readonly summary: string }
  | { readonly kind: "unparsed"; readonly reason: string };

export function JobSearchBar({ onSearch, isSearching }: JobSearchBarProps) {
  const [text, setText] = useState("");
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [parse, setParse] = useState<ParseState>({ kind: "idle" });

  const set = (key: keyof Filters) => (value: string) =>
    setFilters((current) => ({ ...current, [key]: value }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const query = text.trim();
    // The fields as they stand before any parse. A field the candidate
    // filled wins; the parse fills only the ones left empty.
    const typed: Filters = { ...filters };
    let effective = typed;
    let inferred: SearchOverrides = {};
    if (query) {
      setParse({ kind: "parsing" });
      try {
        const parsed = await api.parseSearchQuery({ query });
        inferred = Object.fromEntries(
          Object.entries(parsed.overrides).filter(
            ([, value]) => value != null && (!Array.isArray(value) || value.length > 0),
          ),
        );
        const next: Filters = {
          role: typed.role || parsed.overrides.included_roles?.join(", ") || "",
          location: typed.location || parsed.overrides.locations?.join(", ") || "",
          workplace: typed.workplace || parsed.overrides.workplace_types?.[0] || "",
          seniority: typed.seniority || parsed.overrides.seniority_levels?.[0] || "",
          employment: typed.employment || parsed.overrides.employment_types?.[0] || "",
        };
        setFilters(next);
        effective = next;
        if (parsed.understood) {
          setParse({ kind: "understood", summary: parsed.summary });
        } else {
          // Nothing the model could use - the typed text is still a role
          // worth searching for, which is what the fallback below does.
          setParse({
            kind: "unparsed",
            reason:
              "Nothing in your search named a role, place, or arrangement, so it was searched as written.",
          });
        }
      } catch (error) {
        setParse({
          kind: "unparsed",
          reason:
            error instanceof ApiProblem
              ? `Your search was not parsed (${error.message}); searching as written.`
              : "Your search was not parsed; searching as written.",
        });
      }
    }
    onSearch({ ...inferred, ...overridesFor(effective, query) });
  };

  return (
    <form
      onSubmit={submit}
      aria-label="Job search"
      className="rounded-2xl border border-border bg-raised p-4 shadow-sm sm:p-5"
    >
      <div className="flex flex-col gap-3 sm:flex-row">
        <div className="flex-1">
          <label htmlFor="job-search-text" className="sr-only">
            Describe the job you are looking for
          </label>
          <Input
            id="job-search-text"
            type="search"
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder='Describe the job, e.g. "AI engineer remote in europe"'
            className="h-12 text-base"
          />
        </div>
        <button
          type="submit"
          disabled={isSearching}
          className="min-h-12 rounded-md bg-accent px-5 py-2.5 text-sm font-medium text-accent-text shadow-sm transition-colors hover:bg-accent-hover disabled:opacity-50"
        >
          {isSearching ? "Searching…" : "Search jobs"}
        </button>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <TextField
          id="job-search-role"
          label="Role"
          placeholder="e.g. Backend Engineer"
          value={filters.role}
          onChange={(event) => set("role")(event.target.value)}
        />
        <TextField
          id="job-search-location"
          label="Location"
          placeholder="e.g. Berlin, Egypt, Europe"
          value={filters.location}
          onChange={(event) => set("location")(event.target.value)}
        />
        <SelectField
          id="job-search-workplace"
          label="Workplace"
          options={WORKPLACES.map((item) => ({ ...item }))}
          value={filters.workplace}
          onChange={(event) => set("workplace")(event.target.value)}
        />
        <SelectField
          id="job-search-seniority"
          label="Seniority"
          options={SENIORITIES.map((item) => ({ ...item }))}
          value={filters.seniority}
          onChange={(event) => set("seniority")(event.target.value)}
        />
        <SelectField
          id="job-search-employment"
          label="Employment"
          options={EMPLOYMENT.map((item) => ({ ...item }))}
          value={filters.employment}
          onChange={(event) => set("employment")(event.target.value)}
        />
      </div>

      <ParseNotice state={parse} />
    </form>
  );
}

function ParseNotice({ state }: { readonly state: ParseState }) {
  if (state.kind === "parsing") {
    return (
      <p role="status" className="mt-3 text-sm text-secondary">
        Reading your search…
      </p>
    );
  }
  if (state.kind === "understood") {
    return (
      <p role="status" className="mt-3 text-sm text-secondary">
        Search jobs for: <span className="font-medium text-primary">{state.summary}</span>
      </p>
    );
  }
  if (state.kind === "unparsed") {
    return (
      <p role="status" className="mt-3 text-sm text-status-danger-label">
        {state.reason}
      </p>
    );
  }
  return null;
}

/**
 * The collected filters as the overrides the search accepts.
 *
 * One entry per field that is actually set, and nothing for a field that
 * is not: an empty override would replace the saved preference with
 * nothing, so "no workplace preference" is expressed as *no* field
 * rather than as an empty one. The typed words are the role when the
 * fields hold none - the query was searched as written.
 */
function overridesFor(filters: Filters, query: string): SearchOverrides {
  const overrides: SearchOverrides = {};
  const role = filters.role || query;
  if (role) overrides.included_roles = splitTerms(role);
  if (filters.location) overrides.locations = splitTerms(filters.location);
  if (filters.workplace) overrides.workplace_types = [filters.workplace];
  if (filters.seniority) overrides.seniority_levels = [filters.seniority];
  if (filters.employment) overrides.employment_types = [filters.employment];
  return overrides;
}

/** "a, b; c" -> ["a", "b", "c"]: the fields accept several values. */
function splitTerms(value: string): string[] {
  return value
    .split(/[,;]/)
    .map((part) => part.trim())
    .filter(Boolean)
    .slice(0, 8);
}
