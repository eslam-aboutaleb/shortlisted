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
} from "@/lib/api";

/** The persistence origin column, as `application_answers.origin` stores it. */
export type PersistedOrigin = "PROFILE" | "RESUME" | "GENERATED" | "MANUAL" | "UNKNOWN";

/** The persistence column -> the review vocabulary. */
const PERSISTED_TO_REVIEW: Record<PersistedOrigin, FieldOrigin> = {
  PROFILE: "PROFILE",
  RESUME: "CV_FACT",
  GENERATED: "GENERATED_FROM_CV_AND_JD",
  MANUAL: "USER_PROVIDED",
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
    case "NEEDS_USER":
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
): string {
  switch (origin) {
    case "USER_PROVIDED":
      return "Typed by you";
    case "PROFILE":
      return "From your profile";
    case "NEEDS_USER":
      return "No answer yet - this is yours to decide";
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
      passed: plan.resume_id !== null,
      detail:
        plan.resume_id !== null
          ? "The plan selected a resume to attach."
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
 * candidate is the only party who can move it on. An
 * uncertain submission is the sharpest case — the click
 * happened but no confirmation came back, so nothing may
 * claim the vendor received it (spec §44, §54).
 */
export function needsCandidate(status: string): boolean {
  return (
    status === "SUBMISSION_UNCERTAIN" ||
    status === "BLOCKED" ||
    status === "FAILED" ||
    status === "SKIPPED" ||
    status === "USER_DECLINED"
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
    default:
      return null;
  }
}
