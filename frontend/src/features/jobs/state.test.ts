/**
 * The job and application state model (spec §74).
 *
 * Two vocabularies meet in this file and both are closed:
 * the API's persisted lifecycle (`JobStatus`, `ApplicationStatus`)
 * and the coarse phases the candidate actually reads. The mapping
 * is total in one direction and deliberately partial in the other:
 * every persisted status lands in a phase, but not every phase can
 * be inferred, so an unknown status is *reported* rather than
 * guessed into "NEW".
 *
 * The absent-vs-zero rules are asserted here rather than in a
 * component, because they are value rules:
 *  - an unscored posting has no fit score, and "no fit score" is not "0%";
 *  - a posting that never stated a salary has no salary, and "no
 *    salary" is not "0";
 *  - a funnel stage that cannot be measured has no count, and "no
 *    count" is not "0 postings".
 */

import { describe, expect, it } from "vitest";

import type { FunnelStage, JobSalary } from "@/lib/api";

import {
  APPLICATION_PHASES,
  JOB_PHASES,
  applicationPhase,
  describeUnrecognisedStatus,
  fitScoreLabel,
  formatAmount,
  funnelStageView,
  jobPhase,
  jobPhaseState,
  salaryLabel,
  salaryIsStale,
  salaryRange,
  formatSource,
} from "./state";

describe("job phases (spec §74)", () => {
  it("has exactly the five phases the spec names", () => {
    expect([...JOB_PHASES]).toEqual([
      "NEW",
      "SHORTLISTED",
      "SKIPPED",
      "READY_TO_APPLY",
      "APPLIED",
    ]);
  });

  it("maps every persisted job status onto a phase", () => {
    expect(jobPhase("DISCOVERED")).toBe("NEW");
    expect(jobPhase("NORMALIZED")).toBe("NEW");
    expect(jobPhase("ENRICHED")).toBe("NEW");
    expect(jobPhase("SCORED")).toBe("NEW");
    expect(jobPhase("REJECTED")).toBe("SKIPPED");
    expect(jobPhase("EXPIRED")).toBe("SKIPPED");
    expect(jobPhase("WITHDRAWN")).toBe("SKIPPED");
    expect(jobPhase("SHORTLISTED")).toBe("SHORTLISTED");
    expect(jobPhase("APPLIED")).toBe("APPLIED");
  });

  it("refuses to guess a phase for a status the model has never heard of", () => {
    // Guessing would render an unknown status as "New" — a claim
    // about the posting the backend never made.
    expect(jobPhase("TELEPORTED")).toBeNull();
    expect(jobPhase("")).toBeNull();
  });

  it("describes an unrecognised status by its own name, not as a phase", () => {
    const described = describeUnrecognisedStatus("TELEPORTED");
    expect(described.label).toBe("Teleported");
    expect(described.tone).toBe("neutral");
  });
});

describe("job phase state — a discriminated union", () => {
  it("gives every phase a label, a tone and its own distinguishing field", () => {
    const states = JOB_PHASES.map((phase) => jobPhaseState(phase));
    for (const state of states) {
      expect(state.label.length).toBeGreaterThan(0);
      expect(state.tone.length).toBeGreaterThan(0);
      expect(state.actions.length).toBeGreaterThan(0);
    }
    // The union discriminates: narrowing on `kind` is what makes a
    // phase-specific field readable at all, so these assertions only
    // compile because each field belongs to exactly one variant.
    const flags = states.map((state) => {
      switch (state.kind) {
        case "NEW":
          return `new:${state.shortlistable}`;
        case "SHORTLISTED":
          return `shortlisted:${state.shortlistable}`;
        case "SKIPPED":
          return `skipped:${state.restorable}`;
        case "READY_TO_APPLY":
          return `ready:${state.reviewable}`;
        case "APPLIED":
          return `applied:${state.terminal}`;
      }
    });
    expect(flags).toEqual([
      "new:true",
      "shortlisted:false",
      "skipped:true",
      "ready:true",
      "applied:true",
    ]);
  });

  it("offers the actions that are actually available in each phase", () => {
    expect(jobPhaseState("NEW").actions).toEqual([
      "VIEW",
      "PREPARE",
      "SHORTLIST",
      "SKIP",
      "EXCLUDE_COMPANY",
    ]);
    expect(jobPhaseState("SHORTLISTED").actions).toEqual([
      "VIEW",
      "PREPARE",
      "UNSHORTLIST",
    ]);
    // A skipped posting can come back; an applied one cannot be
    // un-applied by this screen.
    expect(jobPhaseState("SKIPPED").actions).toContain("RESTORE");
    expect(jobPhaseState("SKIPPED").actions).not.toContain("PREPARE");
    expect(jobPhaseState("APPLIED").actions).toEqual(["VIEW", "OPEN_POSTING"]);
    expect(jobPhaseState("READY_TO_APPLY").actions).toContain("REVIEW_APPLICATION");
  });

  it("offers un-shortlisting only on the phase that is actually shortlisted", () => {
    // Rendering "Remove from shortlist" on a posting that is not
    // shortlisted offers an action that cannot do what it says.
    for (const phase of ["NEW", "SKIPPED", "READY_TO_APPLY", "APPLIED"] as const) {
      expect(jobPhaseState(phase).actions).not.toContain("UNSHORTLIST");
    }
    expect(jobPhaseState("SHORTLISTED").actions).toContain("UNSHORTLIST");
  });

  it("never offers to prepare an application from a terminal phase", () => {
    expect(jobPhaseState("APPLIED").actions).not.toContain("PREPARE");
    expect(jobPhaseState("APPLIED").actions).not.toContain("REVIEW_APPLICATION");
  });
});

describe("application phases (spec §74)", () => {
  it("has exactly the eight phases the spec names", () => {
    expect([...APPLICATION_PHASES]).toEqual([
      "DRAFT",
      "PREPARING",
      "IN_PROGRESS",
      "NEEDS_INPUT",
      "READY_FOR_REVIEW",
      "SUBMITTING",
      "SUBMITTED",
      "FAILED",
    ]);
  });

  it("maps the persisted statuses onto the phases a reader sees", () => {
    expect(applicationPhase("DISCOVERED")).toBe("DRAFT");
    expect(applicationPhase("PLANNING")).toBe("DRAFT");
    expect(applicationPhase("PREPARING")).toBe("PREPARING");
    expect(applicationPhase("GATHERING_CONTEXT")).toBe("IN_PROGRESS");
    expect(applicationPhase("GENERATING_ANSWERS")).toBe("IN_PROGRESS");
    expect(applicationPhase("VALIDATING")).toBe("IN_PROGRESS");
    expect(applicationPhase("BLOCKED")).toBe("NEEDS_INPUT");
    expect(applicationPhase("SUBMISSION_UNCERTAIN")).toBe("NEEDS_INPUT");
    expect(applicationPhase("READY_FOR_REVIEW")).toBe("READY_FOR_REVIEW");
    expect(applicationPhase("SUBMITTING")).toBe("SUBMITTING");
    expect(applicationPhase("SUBMITTED")).toBe("SUBMITTED");
    expect(applicationPhase("FAILED")).toBe("FAILED");
  });

  it("reports an outcome the progress model has no phase for, rather than inventing one", () => {
    // A candidate who declined did not fail, and a duplicate is not a
    // failure either; calling either FAILED would be a claim the
    // backend refused to make.
    expect(applicationPhase("SKIPPED")).toBeNull();
    expect(applicationPhase("USER_DECLINED")).toBeNull();
    expect(applicationPhase("DUPLICATE")).toBeNull();
    expect(applicationPhase("REJECTED")).toBeNull();
    expect(applicationPhase("EXPIRED")).toBeNull();
    expect(describeUnrecognisedStatus("USER_DECLINED").label).toBe("User declined");
  });
});

describe("an absent value is never zero", () => {
  it("distinguishes an unscored posting from a zero fit score", () => {
    expect(fitScoreLabel(null)).toBe("Not scored yet");
    // 0 is a real score: nothing in the candidate's CV matched. It is
    // a measurement, so it renders as a measurement.
    expect(fitScoreLabel(0)).toBe("0% fit");
    expect(fitScoreLabel(82)).toBe("82% fit");
  });

  it("distinguishes a posting with no stated salary from a zero salary", () => {
    expect(salaryLabel(null)).toBe("Salary not stated");
    expect(salaryLabel(salary({ min: "0", max: "0" }))).toBe("0 – 0 USD per year");
  });

  it("treats a salary object with no figures as a posting that disclosed nothing", () => {
    // The pipeline can store the shape of a salary it never read a
    // value into. Rendering that as "0 – 0" would be a claim.
    expect(salaryLabel(salary({ state: "SALARY_UNKNOWN" }))).toBe("Salary not stated");
    expect(salaryLabel(salary({ min: null, max: null }))).toBe("Salary not stated");
  });

  it("renders a stated salary as a range with its currency and cadence", () => {
    expect(salaryLabel(salary({ min: "90000", max: "110000" }))).toBe(
      "90,000 – 110,000 USD per year",
    );
  });

  it("quotes an open-ended range without inventing the missing end", () => {
    expect(salaryLabel(salary({ min: "90000", max: null }))).toBe(
      "From 90,000 USD per year",
    );
    expect(salaryLabel(salary({ min: null, max: "110000" }))).toBe(
      "Up to 110,000 USD per year",
    );
  });

  it("groups an amount without changing a single digit of it", () => {
    // The amount is a decimal string on the wire so it cannot drift;
    // re-rendering it through a float would print a number the posting
    // never quoted.
    expect(formatAmount("1234567.89")).toBe("1,234,567.89");
    expect(formatAmount("0")).toBe("0");
    expect(formatAmount("90000")).toBe("90,000");
    expect(formatAmount("99999999999999999999")).toBe("99,999,999,999,999,999,999");
  });

  it("falls back to the normalised projection when the posting stated no range", () => {
    expect(
      salaryLabel(
        salary({
          min: null,
          max: null,
          normalized: {
            annual: { min: money("360000", "EGP"), max: money("480000", "EGP") },
            monthly: null,
          },
        }),
      ),
    ).toBe("360,000 – 480,000 EGP per year");
  });

  it("quotes a projection with only a maximum, rather than dropping it", () => {
    // A stated ceiling with no floor is an open-ended range, not an
    // absence. Reporting it as "Salary not stated" under-reports what
    // the posting disclosed, which is the same class of error as
    // rendering a null as a zero.
    expect(
      salaryLabel(
        salary({
          min: null,
          max: null,
          normalized: {
            annual: { min: null, max: money("480000", "EGP") },
            monthly: null,
          },
        }),
      ),
    ).toBe("Up to 480,000 EGP per year");

    expect(
      salaryLabel(
        salary({
          min: null,
          max: null,
          normalized: {
            annual: null,
            monthly: { min: null, max: money("20000", "EGP") },
          },
        }),
      ),
    ).toBe("Up to 20,000 EGP per month");
  });

  it("quotes a projection with only a minimum", () => {
    expect(
      salaryLabel(
        salary({
          min: null,
          max: null,
          normalized: {
            annual: { min: money("360000", "EGP"), max: null },
            monthly: null,
          },
        }),
      ),
    ).toBe("From 360,000 EGP per year");

    expect(
      salaryLabel(
        salary({
          min: null,
          max: null,
          normalized: {
            annual: null,
            monthly: { min: money("15000", "EGP"), max: null },
          },
        }),
      ),
    ).toBe("From 15,000 EGP per month");
  });

  it("surfaces a stale salary, and only a stale one", () => {
    // A stale figure rendered as fresh is the expensive kind of wrong:
    // the candidate reads a number the pipeline itself no longer
    // trusts. `null` is never stale - it is an absence, which is a
    // different fact.
    expect(salaryIsStale(salary({ state: "SALARY_STALE" }))).toBe(true);
    expect(salaryIsStale(salary({ state: "SALARY_KNOWN" }))).toBe(false);
    expect(salaryIsStale(salary({ state: "SALARY_UNKNOWN" }))).toBe(false);
    expect(salaryIsStale(null)).toBe(false);
  });

  it("still quotes a stale salary, so the figure is readable and marked", () => {
    expect(salaryLabel(salary({ state: "SALARY_STALE" }))).toBe(
      "90,000 – 110,000 USD per year",
    );
    expect(salaryRange(salary({ state: "SALARY_STALE" }))?.state).toBe("SALARY_STALE");
  });
});

describe("funnel stages (spec §55)", () => {
  const stage = (overrides: Partial<FunnelStage>): FunnelStage => ({
    stage: "scored",
    entity: "jobs",
    statuses: ["SCORED"],
    count: 0,
    supported: true,
    ...overrides,
  });

  it("shows a measured zero as a zero", () => {
    const view = funnelStageView(stage({ count: 0 }));
    expect(view.value).toBe("0");
    expect(view.measurable).toBe(true);
    expect(view.note).toBeUndefined();
  });

  it("refuses to show an unmeasurable stage as a zero", () => {
    // The backend cannot count filtered-out postings: nothing
    // persists them. A "0" here would be a measurement nobody took.
    const view = funnelStageView(
      stage({
        stage: "filtered",
        statuses: ["REJECTED"],
        count: null,
        supported: false,
        note: "no row holds a filtered-out posting, so this is unmeasured, not zero.",
      }),
    );
    expect(view.value).toBe("Not measurable");
    expect(view.measurable).toBe(false);
    expect(view.note).toMatch(/unmeasured, not zero/i);
  });

  it("refuses to render a null count even when the stage claims to be supported", () => {
    // The two flags disagreeing is the backend's bug, not the
    // reader's licence to print a zero.
    const view = funnelStageView(stage({ count: null, supported: true }));
    expect(view.value).toBe("Not measurable");
    expect(view.measurable).toBe(false);
  });
});

/** A money amount as the API sends it: a decimal string in a currency. */
function money(amount: string, currency = "USD") {
  return { amount, currency };
}

/**
 * A salary payload, from a shorthand.
 *
 * The shorthand is `min`/`max` amounts because that is what the tests
 * are about; the payload is the real nested shape, so a fixture can
 * never be a shape the server does not send.
 */
function salary(
  overrides: {
    min?: string | null;
    max?: string | null;
    state?: string;
    normalized?: JobSalary["normalized"];
  } = {},
): JobSalary {
  const min = overrides.min === undefined ? "90000" : overrides.min;
  const max = overrides.max === undefined ? "110000" : overrides.max;
  return {
    original: {
      min: min === null ? null : money(min),
      max: max === null ? null : money(max),
      currency: "USD",
      period: "YEARLY",
      raw_text: null,
    },
    normalized: overrides.normalized ?? { annual: null, monthly: null },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: overrides.state ?? "SALARY_KNOWN",
  };
}

describe("formatSource", () => {
  it("names the known boards the way a candidate recognises them", () => {
    expect(formatSource("remoteok")).toBe("Remote OK");
    expect(formatSource("linkedin")).toBe("LinkedIn");
    expect(formatSource("remotive")).toBe("Remotive");
  });

  it("keeps the host-only behaviour for sources it does not know", () => {
    expect(formatSource("https://boards.example.com/acme")).toBe("boards.example.com");
    expect(formatSource("acme-internal")).toBe("acme-internal");
  });
});
