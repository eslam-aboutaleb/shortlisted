/**
 * The browser view (spec §42, §44, §75).
 *
 * Progress is reported in the run's own vocabulary and never as
 * "processing": the candidate is deciding whether to trust a
 * process that is filling a form in a window they cannot see, so
 * "analyzing application question 7 of 14" is information and
 * "working" is not.
 *
 * An interrupt is handed to the candidate rather than handled.
 * The agent does not read an OTP, solve a CAPTCHA or click
 * through an MFA prompt (spec §91); what it can do is put the
 * browser in front of the person and mint the token that lets the
 * run continue afterwards. That is exactly what `POST /pause`
 * does, which is why "Continue in Browser" calls it.
 *
 * The one thing the agent cannot do is stop. It has no way to say
 * "this run is stuck", because it has no way to know it is stuck, so
 * the candidate is given `POST /fail` - offered only where the state
 * machine's table has a `FAIL` edge out of the status the run is
 * really in, and only in a mode that may fail at all. A button
 * appearing here records a transition through the same table the
 * engine writes through, and reports the table's own answer,
 * including the honest "nothing changed" one.
 */

import { useMemo, useState } from "react";

import { PageHeader } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { Label } from "@/components/ui/label";
import { useEventStream, type DomainEvent } from "@/lib/events";
import { ApiProblem } from "@/lib/api";
import type { FieldPayload, PausePayload, StartResponse } from "@/lib/api";

import { useApplicationId } from "./use-application-id";
import {
  useApplicationDetail,
  useFailApplication,
  usePauseApplication,
  useResumeApplication,
} from "./queries";
import { ControlLeaseBanner } from "./ControlLeaseBanner";
import { TransitionOutcome, TransitionRefusal } from "./TransitionNotice";
import {
  candidateAction,
  formatStatus,
  statusTone,
  transitionAffordance,
  transitionNotice,
  transitionRefusal,
  type TransitionNotice,
} from "./types";

/** The run's phases, in the order the state machine moves through them. */
const PHASES = [
  "DISCOVERED",
  "PLANNING",
  "GATHERING_CONTEXT",
  "GENERATING_ANSWERS",
  "VALIDATING",
  "PREPARING",
  "READY_FOR_REVIEW",
  "SUBMITTING",
  "SUBMITTED",
] as const;

function rank(status: string): number {
  const index = PHASES.indexOf(status as (typeof PHASES)[number]);
  return index;
}

const RANK_PREPARING = rank("PREPARING");
const RANK_SUBMITTING = rank("SUBMITTING");

/**
 * What the run is doing, in a sentence (spec §75).
 *
 * The count in the generating message is derived from the plan
 * the candidate is about to approve, so it is a real denominator
 * rather than a spinner's pretence of progress.
 */
export function activityMessage(detail: {
  status: string;
  fields_filled: string[];
  fields_filled_count?: number;
  plan: StartResponse["plan"];
}): string {
  const total = detail.plan.fields.length;
  const done = detail.fields_filled_count ?? detail.fields_filled.length;
  switch (detail.status) {
    case "DISCOVERED":
      return "Found this job and added it to your applications";
    case "PLANNING":
      return "Planning which questions this application asks";
    case "GATHERING_CONTEXT":
      return "Reading the job description against your CV";
    case "GENERATING_ANSWERS":
      return total > 0
        ? `Analyzing application question ${Math.min(done + 1, total)} of ${total}`
        : "Analyzing the application questions";
    case "VALIDATING":
      return "Checking every answer against your CV before anything is sent";
    case "PREPARING":
      return "Opening the application form and filling it";
    case "READY_FOR_REVIEW":
      return "The form is filled and waiting for your review";
    case "SUBMITTING":
      return "Submitting the application";
    case "SUBMITTED":
      return "The vendor confirmed the application";
    default:
      return candidateAction(detail.status) ?? formatStatus(detail.status);
  }
}

interface ChecklistItem {
  label: string;
  state: "done" | "current" | "pending";
  note?: string;
}

/**
 * The progress checklist.
 *
 * Every item is derived from what the API actually reports -
 * attachments, filled steps, the current status and the pause -
 * rather than from a narrative the view would like to tell. An
 * item whose evidence is missing stays "pending": showing it as
 * done because the run "probably got there" is the kind of
 * comfortable lie this screen exists to avoid.
 */
export function progressChecklist(detail: StartResponse): ChecklistItem[] {
  const current = rank(detail.status);
  const pausedForLogin = detail.pause?.reason === "LOGIN_REQUIRED";
  const browserHasRun =
    detail.screenshots.length > 0 ||
    detail.steps_filled.length > 0 ||
    current > RANK_PREPARING;

  const items: ChecklistItem[] = [
    {
      label: "Opened application",
      state:
        browserHasRun || current > RANK_PREPARING
          ? "done"
          : detail.status === "PREPARING"
            ? "current"
            : "pending",
    },
    {
      label: "Logged in",
      state: pausedForLogin ? "current" : current >= RANK_PREPARING ? "done" : "pending",
      note: pausedForLogin ? "The site needs you to sign in" : undefined,
    },
    {
      label: "Resume uploaded",
      state:
        detail.attachments.length > 0
          ? "done"
          : detail.status === "PREPARING"
            ? "current"
            : "pending",
    },
  ];

  const steps = detail.steps_filled.length;
  for (let index = 0; index < Math.max(steps, 1); index += 1) {
    items.push({
      label: `Step ${index + 1} complete`,
      state: index < steps ? "done" : "current",
    });
  }

  items.push({
    label: "Waiting for review",
    state:
      detail.status === "READY_FOR_REVIEW"
        ? "current"
        : current >= RANK_SUBMITTING
          ? "done"
          : "pending",
  });

  return items;
}

const STATE_TEXT = {
  done: "Done",
  current: "In progress",
  pending: "Not started",
} as const;

export function BrowserRoute() {
  return (
    <BrowserView applicationId={useApplicationId("/shell/applications/$id/browser")} />
  );
}

export function BrowserView({ applicationId }: { applicationId: string }) {
  const detail = useApplicationDetail(applicationId);
  const pause = usePauseApplication(applicationId);
  const resume = useResumeApplication(applicationId);
  const fail = useFailApplication(applicationId);

  const [live, setLive] = useState<{
    status?: string;
    fieldsFilled?: number;
    fieldIds?: string[];
  }>({});
  const [surfaced, setSurfaced] = useState(false);
  const [controlError, setControlError] = useState<string | null>(null);
  const [failReason, setFailReason] = useState("");
  const [outcome, setOutcome] = useState<TransitionNotice | null>(null);
  const [failRefusal, setFailRefusal] = useState<string | null>(null);
  // Set from the backend's own answer, never predicted: a `fail` that
  // changed the status also closed the run's browser and dropped it
  // from the registry, so nothing that run held survives. A `fail`
  // answered `changed: false` never got that far - it short-circuits
  // before the run is touched - so the browser is still there.
  const [runReleased, setRunReleased] = useState(false);

  // The stream carries this application's frames only. A frame
  // about another application must not move this screen's
  // progress, or one run's progress would be reported on
  // another's page.
  useEventStream({
    events: [
      "application.status_changed",
      "application.interrupted",
      "application.needs_input",
      "application.resumed",
      "application.fields_filled",
    ],
    onEvent: (event: DomainEvent) => {
      if (event.application_id !== applicationId) {
        return;
      }
      const fields = event.payload["fields_filled"];
      setLive((previous) => ({
        ...previous,
        status:
          typeof event.payload["current"] === "string"
            ? event.payload["current"]
            : previous.status,
        fieldsFilled: typeof fields === "number" ? fields : previous.fieldsFilled,
        fieldIds:
          event.payload["snapshot_version"] === 2 &&
          Array.isArray(event.payload["field_ids"]) &&
          event.payload["field_ids"].every((id) => typeof id === "string")
            ? event.payload["field_ids"]
            : previous.fieldIds,
      }));
    },
  });

  const merged = useMemo<StartResponse | null>(() => {
    if (!detail.data) return null;
    if (
      live.status === undefined &&
      live.fieldsFilled === undefined &&
      live.fieldIds === undefined
    ) {
      return detail.data;
    }
    return {
      ...detail.data,
      status: live.status ?? detail.data.status,
      // The stream reports a count, not field identities. Keep only the IDs
      // observed by the server snapshot; never mark the first N fields filled.
      fields_filled: live.fieldIds ?? detail.data.fields_filled,
    };
  }, [detail.data, live]);

  if (detail.isPending) {
    return (
      <>
        <PageHeader title="Browser Automation" description="Loading the run." />
        <DesktopFirstNote />
        <LoadingState label="Loading the browser session" />
      </>
    );
  }
  if (detail.error) {
    return (
      <>
        <PageHeader
          title="Browser Automation"
          description="The run could not be loaded."
        />
        <DesktopFirstNote />
        <ErrorState error={detail.error} />
      </>
    );
  }
  if (!merged) return null;

  const items = progressChecklist(merged);
  const activity = activityMessage({ ...merged, fields_filled_count: live.fieldsFilled });

  const onSurface = async () => {
    setControlError(null);
    try {
      await pause.mutateAsync();
      setSurfaced(true);
    } catch (error) {
      setControlError(
        error instanceof Error ? error.message : "The browser could not be surfaced.",
      );
    }
  };

  const onResume = async (token: string, answers: Record<string, string> = {}) => {
    setControlError(null);
    try {
      await resume.mutateAsync({ token, answers });
      setSurfaced(false);
    } catch (error) {
      setControlError(
        error instanceof Error ? error.message : "The run could not be resumed.",
      );
    }
  };

  const onMarkFailed = async () => {
    setControlError(null);
    setFailRefusal(null);
    setOutcome(null);
    try {
      const response = await fail.mutateAsync(
        failReason.trim().length > 0 ? { reason: failReason.trim() } : {},
      );
      // The server's answer, both parts of it: the status to show and
      // whether anything was written at all.
      setOutcome(transitionNotice(response));
      setRunReleased((released) => released || response.changed);
      setFailReason("");
    } catch (error) {
      // A 422's detail names the status or the mode it refused on.
      // That sentence is the answer; it is not replaced.
      setFailRefusal(
        error instanceof ApiProblem
          ? error.message
          : error instanceof Error
            ? error.message
            : "The request could not be sent.",
      );
    }
  };

  return (
    <>
      <PageHeader
        title="Browser Automation"
        description="Where the run is, and anything it cannot do without you."
      />
      <DesktopFirstNote />
      <div className="mb-4">
        <ControlLeaseBanner applicationId={applicationId} />
      </div>

      {merged.pause ? (
        <InterruptPanel
          key={merged.pause.resume_token}
          pause={merged.pause}
          questions={pauseQuestions(merged.pause, merged.plan.fields)}
          surfaced={surfaced}
          busy={pause.isPending || resume.isPending}
          onSurface={onSurface}
          onResume={onResume}
        />
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <section className="rounded-lg border border-border-subtle p-4">
            <h2 className="text-sm font-semibold">Current activity</h2>
            <div role="status" aria-live="polite" aria-label="Current activity">
              <StatusBadge status={statusTone(merged.status)}>
                {formatStatus(merged.status)}
              </StatusBadge>
              <p className="mt-2 text-sm">{activity}</p>
              <p className="mt-1 text-xs text-secondary">
                {merged.plan.fields.length} question
                {merged.plan.fields.length === 1 ? "" : "s"} on this form.
              </p>
            </div>
          </section>

          {candidateAction(merged.status) ? (
            <div
              role="alert"
              className="rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              <p className="font-semibold">{formatStatus(merged.status)}</p>
              <p className="mt-1">{candidateAction(merged.status)}</p>
            </div>
          ) : null}

          <section
            aria-label="Progress"
            className="rounded-lg border border-border-subtle p-4"
          >
            <h2 className="text-sm font-semibold">Progress</h2>
            <ul className="mt-3 space-y-2">
              {items.map((item) => (
                <li key={item.label} className="text-sm">
                  <span className="font-medium">{item.label}</span>
                  <span className="ml-2 text-xs text-secondary">
                    {STATE_TEXT[item.state]}
                    {item.note ? ` — ${item.note}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        </div>

        <aside className="space-y-4">
          <section
            aria-label="Controls"
            className="rounded-lg border border-border-subtle p-4"
          >
            <h2 className="text-sm font-semibold">Controls</h2>
            <FailControl
              status={merged.status}
              mode={merged.mode}
              busy={fail.isPending}
              reason={failReason}
              onReason={setFailReason}
              onMarkFailed={() => void onMarkFailed()}
            />
            {controlError !== null ? (
              <p role="alert" className="mt-2 text-sm text-status-danger">
                {controlError}
              </p>
            ) : null}
            {failRefusal !== null ? <TransitionRefusal detail={failRefusal} /> : null}
            <TransitionOutcome notice={outcome} />
          </section>
          <RunEvidence screenshots={merged.screenshots} released={runReleased} />
        </aside>
      </div>
    </>
  );
}

/**
 * The desktop-first note.
 *
 * The progress list and the controls sit side by side on a wide
 * screen and stop being usable on a phone. Rather than let the
 * layout break silently, the view says what it is: the agent
 * keeps running whether or not anyone is watching it.
 */
function DesktopFirstNote() {
  return (
    <p className="mb-4 rounded-lg border border-border-subtle p-4 text-sm lg:hidden">
      This view is desktop-focused. The agent keeps running without you watching it; open
      it on a wider screen to follow along.
    </p>
  );
}

/** How long the API accepts a reason for. Its own bound, not a nicer one. */
const REASON_MAX = 500;

/**
 * "Mark as failed", and the reason that goes with it.
 *
 * The button is shown when the transition table has a `FAIL` edge out
 * of the status the run is actually in, and the run's mode allows
 * failing at all. Anywhere else it is absent rather than disabled: a
 * disabled control that is going to be refused is a control that
 * wastes a press, and one that is going to succeed is a control the
 * candidate is entitled to. Either way the absence is explained -
 * "a disabled control still explains itself", and so does a missing
 * one, because a missing button with no sentence reads as a broken
 * screen rather than as a state machine with an opinion.
 *
 * The reason is optional and bounded, because the candidate may be
 * reporting a failure they watched happen and there may be nothing
 * more they know than "it stopped".
 */
function FailControl({
  status,
  mode,
  busy,
  reason,
  onReason,
  onMarkFailed,
}: {
  status: string;
  mode: string;
  busy: boolean;
  reason: string;
  onReason: (value: string) => void;
  onMarkFailed: () => void;
}) {
  const affordance = transitionAffordance(status, "fail", mode);
  const refusal = transitionRefusal(status, "fail", mode);

  if (affordance === "refused") {
    return (
      <p
        role="status"
        className="mt-3 rounded-md border border-border-subtle p-3 text-xs text-secondary"
      >
        {refusal}
      </p>
    );
  }

  const already = affordance === "unchanged";
  return (
    <>
      <div className="mt-3">
        <Label htmlFor="fail-reason" className="text-xs">
          What happened? (optional)
        </Label>
        <textarea
          id="fail-reason"
          value={reason}
          onChange={(event) => onReason(event.target.value)}
          maxLength={REASON_MAX}
          rows={2}
          aria-describedby="fail-reason-hint"
          className="mt-1 w-full rounded-md border border-border bg-raised px-2 py-1 text-sm"
        />
        <p id="fail-reason-hint" className="mt-1 text-xs text-secondary">
          Recorded on the status change, up to {REASON_MAX} characters. Nothing is sent to
          the vendor and nothing is submitted.
        </p>
      </div>
      <button
        type="button"
        onClick={onMarkFailed}
        disabled={busy}
        className="mt-3 block w-full rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-60"
      >
        {busy ? "Recording…" : "Mark as failed"}
      </button>
      <p className="mt-2 text-xs text-secondary">
        {already
          ? "This run is already recorded as failed, so pressing this reports that nothing changed."
          : "Records this run as failed and closes the browser it was driving. Nothing is submitted."}
      </p>
    </>
  );
}

/**
 * The run's screenshots, and what happened to them.
 *
 * A screenshot list is minted from the run the browser is holding, so
 * it is part of the run rather than a record of it: skip and fail close
 * that browser and drop the run, and the links stop resolving. The
 * notice says so instead of leaving a link that 404s, and a retry is
 * the one transition that leaves the run alone, so after one the links
 * are still there.
 *
 * A dry run ends its run holding exactly this evidence, so the review
 * screen reuses this component rather than a second rendering of it:
 * the screenshots a candidate reads before the real run have to be the
 * ones the run captured, by one piece of code (spec §43).
 */
export function RunEvidence({
  screenshots,
  released,
}: {
  screenshots: string[];
  released: boolean;
}) {
  if (!released && screenshots.length === 0) return null;
  return (
    <section
      aria-label="Run evidence"
      className="rounded-lg border border-border-subtle p-4"
    >
      <h2 className="text-sm font-semibold">Run evidence</h2>
      {released ? (
        <p role="status" className="mt-2 text-sm text-secondary">
          The run&apos;s browser was closed and released when you recorded that failure,
          so its screenshots and progress are no longer available. Retrying starts a fresh
          run.
        </p>
      ) : (
        <ul className="mt-2 space-y-1 text-sm">
          {screenshots.map((href) => (
            <li key={href}>
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="underline"
              >
                Screenshot of the application form
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Why the run stopped, and the two actions that can move it on. */
function InterruptPanel({
  pause,
  questions,
  surfaced,
  busy,
  onSurface,
  onResume,
}: {
  pause: PausePayload;
  questions: FieldPayload[];
  surfaced: boolean;
  busy: boolean;
  onSurface: () => Promise<void>;
  onResume: (token: string, answers?: Record<string, string>) => Promise<void>;
}) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const needsAnswers = pause.reason === "UNKNOWN_QUESTION" && questions.length > 0;
  const unansweredRequired = questions.some(
    (question) =>
      question.required && !hasUserAnswer(question, answers[question.field_id]),
  );

  return (
    <section
      aria-label="User action required"
      className="mb-6 rounded-lg border border-status-action bg-status-action-surface p-4"
    >
      <h2 className="text-sm font-semibold">User action required</h2>
      <p className="mt-1 text-sm">{pause.prompt}</p>
      <p className="mt-1 text-sm text-secondary">
        The site is asking for {reasonPhrase(pause.reason)}. The agent will not answer
        this itself: it opens the browser and waits for you.
      </p>
      {pause.reason === "LOGIN_REQUIRED" ? (
        <p className="mt-2 text-sm text-secondary">
          Sign in or create an account in the opened site yourself. Do not paste passwords
          into chat or application answers. When the form is ready, return here and
          continue.
        </p>
      ) : null}
      {pause.url ? (
        <p className="mt-1 break-all text-xs text-secondary">{pause.url}</p>
      ) : null}

      {needsAnswers ? (
        <div className="mt-4 space-y-3" aria-label="Questions for you">
          <p className="text-sm font-medium">
            The agent could not verify these answers from your CV. Answer them here to
            continue; it will not guess.
          </p>
          {questions.map((question) => (
            <div
              key={question.field_id}
              className="rounded-md border border-border-subtle bg-raised p-3"
            >
              {question.kind === "CHECKBOX" ? (
                <fieldset>
                  <legend className="text-sm font-medium">
                    {question.label}
                    {question.required ? " *" : ""}
                  </legend>
                  <div className="mt-2 flex gap-4">
                    {["yes", "no"].map((value) => (
                      <label key={value} className="flex items-center gap-2 text-sm">
                        <input
                          type="radio"
                          name={`pause-${question.field_id}`}
                          value={value}
                          checked={answers[question.field_id] === value}
                          onChange={() =>
                            setAnswers((current) => ({
                              ...current,
                              [question.field_id]: value,
                            }))
                          }
                        />
                        {value === "yes" ? "Yes" : "No"}
                      </label>
                    ))}
                  </div>
                </fieldset>
              ) : question.kind === "MULTISELECT" && question.options.length > 0 ? (
                <fieldset>
                  <legend className="text-sm font-medium">
                    {question.label}
                    {question.required ? " *" : ""}
                  </legend>
                  <div className="mt-2 space-y-2">
                    {question.options.map((option, index) => {
                      const selected = selectedMultiValues(answers[question.field_id]);
                      return (
                        <label
                          key={option}
                          htmlFor={`pause-${question.field_id}-${index}`}
                          className="flex items-center gap-2 text-sm"
                        >
                          <input
                            id={`pause-${question.field_id}-${index}`}
                            type="checkbox"
                            checked={selected.includes(option)}
                            onChange={(event) => {
                              const next = event.target.checked
                                ? [...selected, option]
                                : selected.filter((value) => value !== option);
                              setAnswers((current) => ({
                                ...current,
                                [question.field_id]: JSON.stringify(next),
                              }));
                            }}
                          />
                          {option}
                        </label>
                      );
                    })}
                  </div>
                </fieldset>
              ) : question.options.length > 0 ? (
                <>
                  <Label htmlFor={`pause-${question.field_id}`} className="text-sm">
                    {question.label}
                    {question.required ? " *" : ""}
                  </Label>
                  <select
                    id={`pause-${question.field_id}`}
                    value={answers[question.field_id] ?? ""}
                    onChange={(event) =>
                      setAnswers((current) => ({
                        ...current,
                        [question.field_id]: event.target.value,
                      }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-input px-3 py-2 text-sm"
                  >
                    <option value="">Choose an answer</option>
                    {question.options.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </>
              ) : (
                <>
                  <Label htmlFor={`pause-${question.field_id}`} className="text-sm">
                    {question.label}
                    {question.required ? " *" : ""}
                  </Label>
                  <textarea
                    id={`pause-${question.field_id}`}
                    value={answers[question.field_id] ?? ""}
                    rows={3}
                    onChange={(event) =>
                      setAnswers((current) => ({
                        ...current,
                        [question.field_id]: event.target.value,
                      }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-input px-3 py-2 text-sm"
                  />
                </>
              )}
              <p className="mt-1 text-xs capitalize text-secondary">
                {question.category.replaceAll("_", " ")}
                {question.required ? " · required" : " · optional"}
              </p>
            </div>
          ))}
          {!surfaced ? (
            <button
              type="button"
              onClick={() => void onSurface()}
              disabled={busy}
              className="rounded-md border border-border bg-raised px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
            >
              Inspect the form in browser
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => void onResume(pause.resume_token, answers)}
            disabled={busy || unansweredRequired}
            className="rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "Continuing…" : "Save answers and continue"}
          </button>
        </div>
      ) : null}

      {!needsAnswers && surfaced ? (
        <>
          <p role="status" className="mt-3 text-sm">
            The browser window is open. Finish the step there, then continue the run
            below.
          </p>
          <button
            type="button"
            onClick={() => void onResume(pause.resume_token)}
            disabled={busy}
            className="mt-2 rounded-md border border-border bg-raised px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
          >
            I have finished — continue the run
          </button>
        </>
      ) : !needsAnswers ? (
        <button
          type="button"
          onClick={() => void onSurface()}
          disabled={busy}
          className="mt-3 rounded-md border border-border bg-raised px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          Continue in browser
        </button>
      ) : null}
    </section>
  );
}

/** Resolve the field IDs in the pause into the typed controls from the form. */
function pauseQuestions(pause: PausePayload, fields: FieldPayload[]): FieldPayload[] {
  if (pause.reason !== "UNKNOWN_QUESTION") return [];
  const fieldIds = pause.context["field_ids"];
  if (!Array.isArray(fieldIds)) return [];
  const byId = new Map(fields.map((field) => [field.field_id, field]));
  return fieldIds
    .filter((fieldId): fieldId is string => typeof fieldId === "string")
    .map((fieldId) => byId.get(fieldId))
    .filter(
      (field): field is FieldPayload =>
        field !== undefined && field.kind !== "FILE" && field.kind !== "UNKNOWN",
    );
}

function selectedMultiValues(raw: string | undefined): string[] {
  if (!raw) return [];
  try {
    const value: unknown = JSON.parse(raw);
    return Array.isArray(value)
      ? value.filter((item): item is string => typeof item === "string")
      : [];
  } catch {
    return [];
  }
}

function hasUserAnswer(question: FieldPayload, raw: string | undefined): boolean {
  if (question.kind === "MULTISELECT") return selectedMultiValues(raw).length > 0;
  return Boolean(raw?.trim());
}

/** The interrupt reason as a person reads it, not as an enum. */
function reasonPhrase(reason: string): string {
  switch (reason) {
    case "OTP_REQUIRED":
      return "a one-time code";
    case "MFA_REQUIRED":
      return "a multi-factor code";
    case "LOGIN_REQUIRED":
      return "you to sign in";
    case "CAPTCHA_DETECTED":
      return "a CAPTCHA";
    case "CREDENTIALS_MISSING":
      return "credentials it does not have";
    case "UNKNOWN_QUESTION":
      return "an answer to a question the agent does not know";
    default:
      return reason
        .split("_")
        .filter((word) => word.length > 0)
        .map((word) => word.toLowerCase())
        .join(" ");
  }
}
