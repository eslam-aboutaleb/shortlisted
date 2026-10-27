/**
 * Application view models (spec §41, §74).
 *
 * The review screen is the one place the candidate sees what the
 * system believes and where it came from, so the mapping from the
 * API's vocabularies onto badge labels lives here, in one module,
 * rather than scattered across components:
 *
 *  - the planner's `FieldOrigin` (what the plan says), and
 *  - the persistence origin column (what an edit changed),
 *
 * are two vocabularies for one idea. A persisted answer that the
 * candidate edited is `MANUAL` on the wire and `USER_PROVIDED` on
 * the screen; both names for the same fact must render the same
 * badge, or the candidate cannot trust the badge.
 */

import type {
  AnswerPayload,
  CareerFact,
  FieldOrigin,
  FieldPayload,
  PlanPayload,
  TransitionEvent,
  TransitionResponse,
} from "@/lib/api";

/** The persistence origin column, as `application_answers.origin` stores it. */
export type PersistedOrigin =
  "PROFILE" | "RESUME" | "GENERATED" | "MANUAL" | "ANSWER_BANK" | "UNKNOWN";

/** The persistence column -> the review vocabulary. */
const PERSISTED_TO_REVIEW: Record<PersistedOrigin, FieldOrigin> = {
  PROFILE: "PROFILE",
  RESUME: "CV_FACT",
  GENERATED: "GENERATED_FROM_CV_AND_JD",
  MANUAL: "USER_PROVIDED",
  ANSWER_BANK: "PREVIOUS_ANSWER",
  UNKNOWN: "NEEDS_USER",
};

/** Translate a persisted answer's origin into the review vocabulary. */
export function persistedOrigin(origin: string): FieldOrigin {
  return PERSISTED_TO_REVIEW[origin as PersistedOrigin] ?? "NEEDS_USER";
}

/**
 * The origin a field shows on the review screen.
 *
 * A candidate edit outranks the plan: once the candidate has typed
 * a value, the value is theirs, whatever the planner proposed.
 */
export function effectiveOrigin(
  field: FieldPayload,
  persisted: AnswerPayload | null,
): FieldOrigin {
  if (persisted?.edited_by_user) return "USER_PROVIDED";
  return field.origin;
}

/** The value a field shows: the candidate's edit, else the plan's. */
export function effectiveValue(
  field: FieldPayload,
  persisted: AnswerPayload | null,
): string {
  return persisted?.value ?? field.answer;
}

/**
 * The agent's draft for a field the documents could not answer.
 *
 * Shown only while the field is still unanswered and the candidate has
 * not taken it over: once a value exists - typed by them, or stored
 * from the pause - the draft has said everything it had to say, and
 * leaving it on screen would offer as a proposal an answer that is
 * already settled.
 */
export function effectiveDraft(
  field: FieldPayload,
  persisted: AnswerPayload | null,
): string {
  if (persisted?.edited_by_user) return "";
  if (effectiveValue(field, persisted).trim().length > 0) return "";
  return field.draft ?? "";
}

/** Whether the field carries a value the system could send. */
export function isAnswered(
  field: FieldPayload,
  persisted: AnswerPayload | null,
): boolean {
  return effectiveValue(field, persisted).trim().length > 0 || field.resume_id !== null;
}

/** The badge an origin renders as (spec §41: never colour alone). */
export interface OriginBadge {
  label: string;
  tone: "success" | "info" | "action" | "uncertain";
}

export function originBadge(origin: FieldOrigin): OriginBadge {
  switch (origin) {
    case "PROFILE":
      return { label: "✓ Profile", tone: "success" };
    case "CV_FACT":
      return { label: "✓ CV Fact", tone: "success" };
    case "GENERATED_FROM_CV_AND_JD":
      return { label: "Generated", tone: "info" };
    case "USER_PROVIDED":
      return { label: "You", tone: "action" };
    case "PREVIOUS_ANSWER":
      return { label: "Previous answer", tone: "info" };
    case "NEEDS_USER":
    default:
      return { label: "Needs you", tone: "uncertain" };
  }
}

/**
 * The line under an answer that says where it came from
 * (spec §41). A generated answer must name the evidence it was
 * written from, not merely assert that it is grounded: the
 * candidate can only check a derivation they can see.
 *
 * Evidence is quoted as the excerpt the fact carries, because
 * that is the text the fact was extracted from; a fact with no
 * excerpt falls back to its title so the line is never empty
 * while the answer claims a source.
 */
export function sourceLine(
  field: FieldPayload,
  origin: FieldOrigin,
  facts: Map<string, CareerFact>,
  draft = "",
): string {
  switch (origin) {
    case "USER_PROVIDED":
      return "Typed by you";
    case "PREVIOUS_ANSWER":
      return field.note ?? "Reused your exact previous answer for this employer";
    case "PROFILE":
      return "From your profile";
    case "NEEDS_USER":
      return draft
        ? "No answer yet — the agent drafted text below for you to confirm"
        : "No answer yet - this is yours to decide";
    case "CV_FACT":
    case "GENERATED_FROM_CV_AND_JD": {
      const parts = field.evidence_ids
        .map((id) => {
          const fact = facts.get(id);
          if (!fact) return null;
          const excerpt = fact.evidence[0]?.excerpt;
          return excerpt && excerpt.length > 0 ? excerpt : fact.title;
        })
        .filter((part): part is string => part !== null);
      if (origin === "CV_FACT") {
        return parts.length > 0
          ? `Read from your CV: ${parts.join(" • ")}`
          : "Read from your CV";
      }
      const generatedFrom = [...parts];
      // The job description is half of what a generated answer was
      // written from, and it is not a career fact, so it is named
      // rather than listed as evidence.
      generatedFrom.push("Job requirements");
      return `Generated from: ${generatedFrom.join(" • ")}`;
    }
  }
}

/** The categories only the candidate may answer (spec §20, §21, §53). */
export const PROTECTED_CATEGORIES: ReadonlySet<string> = new Set([
  "salary",
  "eeo",
  "legal",
]);

/**
 * The pre-submission readiness checklist (spec §53), re-derived from
 * the plan's own data — the same rules the backend enforces, so what
 * the screen calls "ready" is what the submit endpoint accepts:
 *
 *  1. every required field carries an answer;
 *  2. a resume is selected;
 *  3. every answer is grounded (an accountable origin, not a guess);
 *  4. no required field is left to the candidate;
 *  5. salary, EEO, legal and checkbox answers are the candidate's own.
 *
 * The resume is the one the *send path* uses, passed in by the caller
 * (`resumeId ?? plan.resume_id` on the review screen). Computing it
 * from `plan.resume_id` instead would describe a resume the submit
 * call will not attach: a candidate who picks a different document —
 * or picks any document at all when the plan has none — would be told
 * "No resume is selected" beside a Submit button waiting on exactly
 * that check.
 */
export interface ReadinessCheck {
  id: string;
  label: string;
  passed: boolean;
  detail: string;
}

export function readinessChecks(
  plan: PlanPayload,
  persisted: Map<string, AnswerPayload>,
  selectedResume: string | null,
): ReadinessCheck[] {
  const fields = plan.fields;
  const withOrigin = fields.map((field) => ({
    field,
    persisted: persisted.get(field.field_id) ?? null,
    origin: effectiveOrigin(field, persisted.get(field.field_id) ?? null),
    answered: isAnswered(field, persisted.get(field.field_id) ?? null),
  }));

  const requiredUnanswered = withOrigin.filter(
    (entry) => entry.field.required && !entry.answered,
  );
  const ungrounded = withOrigin.filter(
    (entry) => entry.answered && entry.origin === "NEEDS_USER",
  );
  const unknownRequired = withOrigin.filter(
    (entry) => entry.field.required && entry.origin === "NEEDS_USER",
  );
  const notUserProvided = withOrigin.filter(
    (entry) =>
      entry.answered &&
      entry.origin !== "USER_PROVIDED" &&
      (PROTECTED_CATEGORIES.has(entry.field.category) || entry.field.kind === "CHECKBOX"),
  );

  return [
    {
      id: "required-answered",
      label: "All required fields answered",
      passed: requiredUnanswered.length === 0,
      detail:
        requiredUnanswered.length === 0
          ? "Every required field carries a value."
          : `${requiredUnanswered.length} required field(s) have no answer: ${requiredUnanswered
              .map((entry) => entry.field.label)
              .join(", ")}.`,
    },
    {
      id: "resume-selected",
      label: "Resume uploaded",
      passed: selectedResume !== null,
      detail:
        selectedResume !== null
          ? "A resume is selected to attach to this application."
          : "No resume is selected for this application.",
    },
    {
      id: "answers-grounded",
      label: "All answers grounded",
      passed: ungrounded.length === 0,
      detail:
        ungrounded.length === 0
          ? "Every answer names its source."
          : `${ungrounded.length} answer(s) have no accountable source: ${ungrounded
              .map((entry) => entry.field.label)
              .join(", ")}.`,
    },
    {
      id: "no-unknown-required",
      label: "No unknown required fields",
      passed: unknownRequired.length === 0,
      detail:
        unknownRequired.length === 0
          ? "No required field is left for you to decide."
          : `${unknownRequired.length} required field(s) need your decision: ${unknownRequired
              .map((entry) => entry.field.label)
              .join(", ")}.`,
    },
    {
      id: "salary-accepted",
      label: "Salary accepted",
      passed: notUserProvided.length === 0,
      detail:
        notUserProvided.length === 0
          ? "Salary, EEO, legal and checkbox answers are your own."
          : `${notUserProvided.length} answer(s) must be yours (salary, EEO, legal or a checkbox): ${notUserProvided
              .map((entry) => entry.field.label)
              .join(", ")}.`,
    },
  ];
}

/** Whether every readiness check passes — the only state Submit may enable. */
export function isReady(checks: ReadinessCheck[]): boolean {
  return checks.every((check) => check.passed);
}

/**
 * Why each field keeps Submit shut, by field id — the per-row view of
 * the readiness checklist.
 *
 * The checklist names the rules; this names the rows, so a candidate
 * reading the table can see *which* questions are in the way instead of
 * counting labels in a paragraph. The two are derived from the same data
 * on purpose: a row highlighted here is always a rule failing there, and
 * a field with no entry here is one no check is failing on.
 *
 * A draft never clears a field. The backend keeps the agent's text out
 * of `answer` for exactly this reason, so an unanswered required
 * question stays unanswered however good its draft looks — and the row
 * says so, rather than showing the draft as though it settled anything.
 */
export function blockedFields(
  plan: PlanPayload,
  persisted: Map<string, AnswerPayload>,
): Map<string, string> {
  const reasons = new Map<string, string>();
  for (const field of plan.fields) {
    const row = persisted.get(field.field_id) ?? null;
    const draft = effectiveDraft(field, row);
    const reason = blockingReason(field, row, draft);
    if (reason !== null) reasons.set(field.field_id, reason);
  }
  return reasons;
}

/** Why one field keeps Submit shut, or null when it does not. */
export function blockingReason(
  field: FieldPayload,
  persisted: AnswerPayload | null,
  draft = "",
): string | null {
  const origin = effectiveOrigin(field, persisted);
  if (!isAnswered(field, persisted)) {
    if (!field.required) return null;
    return draft
      ? "Required and unanswered — the draft below is the agent's, not yours"
      : "Required and unanswered";
  }
  if (origin === "NEEDS_USER") return "Not confirmed by you yet";
  if (
    origin !== "USER_PROVIDED" &&
    (PROTECTED_CATEGORIES.has(field.category) || field.kind === "CHECKBOX")
  ) {
    return "Only you may answer this";
  }
  return null;
}

/* -------------------------------------------------------------------------- */
/* Status vocabulary (spec §74)                                               */
/* -------------------------------------------------------------------------- */

/** `applications.status` values, as the API returns them. */
export type ApplicationStatus =
  | "DISCOVERED"
  | "PLANNING"
  | "GATHERING_CONTEXT"
  | "GENERATING_ANSWERS"
  | "VALIDATING"
  | "PREPARING"
  | "READY_FOR_REVIEW"
  /**
   * Where a dry run stops: the form was filled and screenshotted, and the
   * vendor's submit control was never clicked. A stop, not a review - no
   * submission can be pressed from here, and `SUBMIT_REACHABLE` stays
   * without it on purpose (spec §43).
   */
  | "DRY_RUN_COMPLETED"
  | "SUBMITTING"
  | "SUBMITTED"
  | "SUBMISSION_UNCERTAIN"
  | "REJECTED"
  | "DUPLICATE"
  | "EXPIRED"
  | "FAILED"
  | "BLOCKED"
  | "SKIPPED"
  | "USER_DECLINED";

/** The badge tone each status carries — never colour alone, always a label. */
export function statusTone(
  status: string,
):
  | "neutral"
  | "info"
  | "progress"
  | "ready"
  | "action"
  | "success"
  | "uncertain"
  | "danger" {
  switch (status) {
    case "READY_FOR_REVIEW":
      return "ready";
    // A dry run stopped beside review, and it is an answer the candidate
    // asked for rather than a step the system is still taking.
    case "DRY_RUN_COMPLETED":
      return "info";
    case "SUBMITTED":
      return "success";
    case "SUBMISSION_UNCERTAIN":
      return "uncertain";
    case "FAILED":
    case "BLOCKED":
      return "danger";
    case "REJECTED":
    case "DUPLICATE":
    case "EXPIRED":
    case "SKIPPED":
    case "USER_DECLINED":
      return "neutral";
    case "DISCOVERED":
    case "PLANNING":
    case "GATHERING_CONTEXT":
    case "GENERATING_ANSWERS":
    case "VALIDATING":
    case "PREPARING":
    case "SUBMITTING":
      return "progress";
    default:
      return "neutral";
  }
}

/**
 * Sentence case, not Title Case: "READY_FOR_REVIEW" is a
 * database enum, and a label the candidate reads as prose
 * starts its first word and stops capitalising the rest.
 */
function sentenceCase(value: string): string {
  return value
    .split("_")
    .filter((word) => word.length > 0)
    .map((word, index) =>
      index === 0
        ? word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
        : word.toLowerCase(),
    )
    .join(" ");
}

/** "READY_FOR_REVIEW" -> "Ready for review". */
export function formatStatus(status: string): string {
  return sentenceCase(status);
}

/** The operation modes, as the capability ladder they are (spec §43). */
export function formatMode(mode: string): string {
  return sentenceCase(mode);
}

/**
 * Statuses that are not "done": the run stopped and the
 * candidate is the only party who can move it on. A dry run
 * is one of them: nothing was sent, and the run is waiting
 * on them to read the screenshots and ask for the real one.
 */
export function needsCandidate(status: string): boolean {
  return (
    status === "SUBMISSION_UNCERTAIN" ||
    status === "BLOCKED" ||
    status === "FAILED" ||
    status === "SKIPPED" ||
    status === "USER_DECLINED" ||
    status === "DRY_RUN_COMPLETED"
  );
}

/** What the candidate must do about a status the system cannot finish. */
export function candidateAction(status: string): string | null {
  switch (status) {
    case "SUBMISSION_UNCERTAIN":
      return "Needs you: the click was sent but no confirmation came back. Confirm with the company whether they received this application.";
    case "BLOCKED":
      return "Needs you: the run is blocked until you clear it.";
    case "FAILED":
      return "Needs you: the run failed. Review the reason before retrying.";
    case "SKIPPED":
      return "Needs you: this application was skipped and never submitted.";
    case "USER_DECLINED":
      return "You declined this application. It was never submitted.";
    case "DRY_RUN_COMPLETED":
      return "Needs you: this was a dry run — the form was filled and screenshotted, and nothing was submitted. Read the screenshots, then retry to run it for real.";
    default:
      return null;
  }
}

/* -------------------------------------------------------------------------- */
/* Skip, fail, retry - the three transitions the candidate asks for by hand    */
/* -------------------------------------------------------------------------- */
//
// `backend/app/domain/application/state_machine.py`'s `TRANSITIONS` table is
// the only definition of what a status change is, and the API compares its
// answer with that table rather than with anything written here. So every set
// below is that table read off column by column, and nothing is a guess:
//
//   * `SKIP_FROM` is every status with a `SKIP` edge. `SUBMITTING` is not in
//     it - the table has no skip edge out of a submission in progress, so a
//     button offered there would be refused.
//   * `FAIL_FROM` is every status with a `FAIL` edge, `SUBMITTING` included:
//     a submission that visibly went wrong is the case a person is most
//     likely to be looking at.
//   * `RETRY_FROM` is every status with a `RETRY` edge. A retry must not
//     re-enter `SUBMITTING` without passing review again, which is why the
//     table sends `SUBMITTING` back to `READY_FOR_REVIEW`.
//   * `DRY_RUN_COMPLETED` is in `RETRY_FROM` and in neither of the other
//     two, which is its one edge: it is the status a dry run rests in, and
//     its way out is `RETRY` -> `DISCOVERED`, a real run from the top.
//     `SKIP` and `FAIL` are deliberately absent - a dry run that filled the
//     form and captured its review page was neither declined nor a failure.
//
// The `*_TARGETS` sets are the statuses each event can produce. An
// application already sitting in one of them is answered `changed: false`
// rather than refused, because the API checks idempotency before it consults
// the table - so those are offered too, and what they mean is different.
/** `TRANSITIONS[status]` contains `SKIP`. */
const SKIP_FROM: ReadonlySet<string> = new Set([
  "DISCOVERED",
  "PLANNING",
  "GATHERING_CONTEXT",
  "GENERATING_ANSWERS",
  "VALIDATING",
  "PREPARING",
  "READY_FOR_REVIEW",
]);

/** `TRANSITIONS[status]` contains `FAIL`. */
const FAIL_FROM: ReadonlySet<string> = new Set([...SKIP_FROM, "SUBMITTING"]);

/** `TRANSITIONS[status]` contains `RETRY`. */
const RETRY_FROM: ReadonlySet<string> = new Set([
  "SUBMITTING",
  "FAILED",
  "BLOCKED",
  "SKIPPED",
  "USER_DECLINED",
  "DRY_RUN_COMPLETED",
]);

/** Every status `SKIP` can produce. */
const SKIP_TARGETS: ReadonlySet<string> = new Set(["SKIPPED"]);
/** Every status `FAIL` can produce. */
const FAIL_TARGETS: ReadonlySet<string> = new Set(["FAILED"]);
/** Every status `RETRY` can produce: `DISCOVERED` and `READY_FOR_REVIEW`. */
const RETRY_TARGETS: ReadonlySet<string> = new Set(["DISCOVERED", "READY_FOR_REVIEW"]);

/**
 * The statuses from which a submission can still be reached at all.
 *
 * `TRANSITIONS[READY_FOR_REVIEW]` has exactly one edge into `SUBMITTING`
 * - `USER_APPROVED`, and `USER_APPROVED` is what `/submit` sends - so it
 * is the only status where the Submit button can mean anything. Every
 * other status, `SKIPPED` and `FAILED` and `SUBMITTED` included, has no
 * edge into `SUBMITTING` from anywhere.
 *
 * `DRY_RUN_COMPLETED` is the sharpest illustration: it sits beside review,
 * but nothing may be sent from it - the table has no `USER_APPROVED` edge
 * out of it. The statuses are the vocabulary; the table is the gate.
 *
 * This is a statement about the table, not about readiness: it does not
 * weaken the checklist, the EEO disposition or the explicit click, and
 * it is only ever an *additional* reason the button is shut. Leaving it
 * out would mean offering a Submit that the backend refuses the moment
 * a candidate skipped the application two buttons away.
 */
const SUBMIT_REACHABLE: ReadonlySet<string> = new Set(["READY_FOR_REVIEW"]);

export function submitReachable(status: string): boolean {
  return SUBMIT_REACHABLE.has(status);
}

/** Why Submit cannot be pressed from a status with no route into `SUBMITTING`. */
export function submitRefusal(status: string): string | null {
  if (submitReachable(status)) return null;
  return `This application is ${formatStatus(
    status,
  )}, and the lifecycle has no step from here into a submission. Submit is not available.`;
}

const EDGES: Record<TransitionEvent, ReadonlySet<string>> = {
  skip: SKIP_FROM,
  fail: FAIL_FROM,
  retry: RETRY_FROM,
};

const TARGETS: Record<TransitionEvent, ReadonlySet<string>> = {
  skip: SKIP_TARGETS,
  fail: FAIL_TARGETS,
  retry: RETRY_TARGETS,
};

/**
 * The only operation mode that may reach `FAILED` or be retried.
 *
 * `state_machine.SUBMITTING_MODES` is an allow-list of exactly this one
 * mode, so any other mode is refused with a 422 naming it. A button that
 * would be refused is not offered at all; the alternative is a control
 * that looks available and then explains itself by failing.
 */
export const FAILING_MODES: ReadonlySet<string> = new Set(["REVIEW_AND_SUBMIT"]);

/**
 * What one control would do if the candidate pressed it.
 *
 *  - `moves`: the table has the edge, so the status will change.
 *  - `unchanged`: the application is already in a status this event
 *    produces, so the answer is `changed: false` - a real answer, not
 *    an error, and the reason a double click is harmless.
 *  - `refused`: the backend would answer 422, so the control is hidden.
 */
export type TransitionAffordance = "moves" | "unchanged" | "refused";

export function transitionAffordance(
  status: string,
  event: TransitionEvent,
  mode: string,
): TransitionAffordance {
  // The mode gate is checked before idempotency, so a `PREPARE_ONLY`
  // run is refused even for a status the event could otherwise be a
  // no-op on. `skip` has no mode gate at all.
  if (event !== "skip" && !FAILING_MODES.has(mode)) return "refused";
  if (EDGES[event].has(status)) return "moves";
  if (TARGETS[event].has(status)) return "unchanged";
  return "refused";
}

/** All three controls' answers for one status and mode. */
export interface TransitionAvailability {
  skip: TransitionAffordance;
  fail: TransitionAffordance;
  retry: TransitionAffordance;
}

export function transitionAvailability(
  status: string,
  mode: string,
): TransitionAvailability {
  return {
    skip: transitionAffordance(status, "skip", mode),
    fail: transitionAffordance(status, "fail", mode),
    retry: transitionAffordance(status, "retry", mode),
  };
}

const CONTROL_NAME: Record<TransitionEvent, string> = {
  skip: "Skip this application",
  fail: "Mark as failed",
  retry: "Retry this application",
};

/**
 * Why a control is not offered, in a sentence the candidate can act on.
 *
 * A control that is absent still owes an explanation: "nothing here"
 * reads as a broken screen rather than as a state machine that has an
 * opinion. The mode case names the mode, because the backend's refusal
 * names it too and the two must not tell different stories.
 */
export function transitionRefusal(
  status: string,
  event: TransitionEvent,
  mode: string,
): string | null {
  if (transitionAffordance(status, event, mode) !== "refused") return null;
  if (event !== "skip" && !FAILING_MODES.has(mode)) {
    return `${CONTROL_NAME[event]} is not available: this application runs in ${formatMode(
      mode,
    )} mode, and only Review and submit runs may fail or be retried.`;
  }
  return `${CONTROL_NAME[event]} is not available from ${formatStatus(
    status,
  )}: the lifecycle has no such step from here.`;
}

/**
 * The transition's outcome, as the candidate is told it.
 *
 * `changed: false` is rendered as its own honest headline - "already
 * skipped, so nothing changed" - rather than as a success claim about a
 * status that did not move, and never as a failure: nothing went wrong
 * and the backend did not refuse anything.
 */
export interface TransitionNotice {
  /** False for the idempotent answer, which is a success. */
  changed: boolean;
  /** The status after the request, exactly as the server reported it. */
  status: string;
  title: string;
  detail: string;
  /** The candidate's own reason, echoed back when they gave one. */
  reason: string | null;
}

export function transitionNotice(response: TransitionResponse): TransitionNotice {
  const status = formatStatus(response.status);
  const reason = response.reason ? response.reason : null;
  const echo = reason === null ? "" : ` Your reason: “${reason}”.`;

  if (!response.changed) {
    const already: Record<TransitionEvent, string> = {
      skip: "Already skipped",
      fail: "Already failed",
      retry: "Nothing to retry",
    };
    const because: Record<TransitionEvent, string> = {
      skip: "this application was already skipped",
      fail: "this application was already marked failed",
      retry: `this application is already ${status.toLowerCase()}`,
    };
    return {
      changed: false,
      status: response.status,
      title: already[response.event],
      detail: `The request was answered and nothing was written, because ${
        because[response.event]
      }.${echo}`,
      reason,
    };
  }

  const titles: Record<TransitionEvent, string> = {
    skip: "Skipped",
    fail: "Marked as failed",
    retry: "Retry recorded",
  };
  const details: Record<TransitionEvent, string> = {
    skip: `The application is now ${status}. Nothing was sent, and the run's browser was closed and released.`,
    fail: `The application is now ${status}. The run's browser was closed and released.`,
    retry: `The application is now ${status}. The run was kept, so nothing it had already worked out was thrown away.`,
  };
  return {
    changed: true,
    status: response.status,
    title: titles[response.event],
    detail: `${details[response.event]}${echo}`,
    reason,
  };
}
