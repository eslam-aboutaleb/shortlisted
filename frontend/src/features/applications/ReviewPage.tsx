/**
 * The conventional application review screen (spec §41, §53).
 *
 * The agent has filled an ATS form; this is where a person reviews
 * the answers before deciding whether it is sent. Three properties
 * are structural rather than cosmetic, and the tests below hold each:
 *
 *  1. **Nothing is submitted without a person.** Submit is
 *     disabled until every readiness check passes and the EEO
 *     and legal disposition has been chosen, and even then it
 *     submits only when it is pressed.
 *  2. **Every answer is attributable.** Each row carries an
 *     origin badge and the source line it was derived from, so
 *     "the model wrote this" is checkable rather than trusted.
 *  3. **A refusal is shown, not swallowed.** When the backend
 *     refuses a submit, its own words are rendered. The reason
 *     is the entire value of the refusal, so a generic failure
 *     message would be a lie of omission.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { StickyActionBar } from "@/components/ui/sticky-action-bar";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiProblem, api } from "@/lib/api";
import type {
  AnswerPayload,
  CareerFact,
  FieldPayload,
  FitDimension,
  ResumeSummary,
  StartResponse,
  SubmissionPreview,
  TransitionEvent,
} from "@/lib/api";

import { AnswerEditor } from "./AnswerEditor";
import { SubmissionPreviewDialog } from "./SubmissionPreviewDialog";
import { AnswerRow } from "./AnswerRow";
import { ReadinessPanel } from "./ReadinessPanel";
import { RunEvidence } from "./BrowserView";
import { useApplicationId } from "./use-application-id";
import { WarningsList } from "./WarningsList";
import {
  useApplicationDetail,
  useAnswers,
  useCareerFacts,
  useJob,
  usePatchAnswer,
  usePutAnswers,
  useResumeList,
  useRetryApplication,
  useSkipApplication,
  useSubmitApplication,
} from "./queries";
import { TransitionOutcome, TransitionRefusal } from "./TransitionNotice";
import {
  candidateAction,
  blockedFields,
  formatMode,
  formatStatus,
  isReady,
  readinessChecks,
  statusTone,
  submitReachable,
  submitRefusal,
  transitionAvailability,
  transitionNotice,
  transitionRefusal,
  type TransitionAvailability,
  type TransitionNotice,
} from "./types";
import { fitScoreLabel, salaryIsStale, salaryLabel } from "@/features/jobs/state";

/**
 * The EEO and legal dispositions the submit call records.
 *
 * The vocabulary is the candidate's, and "prefer not to answer"
 * is an ordinary choice rather than a fallback: spec §20 says
 * EEO answers are never inferred, so no option is preselected
 * and Submit stays shut until a person picks one.
 */
const EEO_OPTIONS = [
  { value: "prefer_not_to_answer", label: "Prefer not to answer" },
  { value: "confirmed_accurate", label: "The answers here are accurate" },
  {
    value: "no_such_question",
    label: "This form asked no EEO or legal question",
  },
] as const;

/**
 * What each of the five rubric dimensions is called, in the vocabulary
 * the candidate reads.
 *
 * The map is presentation, not invention: the backend validates every
 * dimension name against its own closed set (`SCORING_DIMENSIONS`), so a
 * name outside this table cannot arrive — and one that ever did would
 * render by its stored id, exactly the way an unknown status renders by
 * its own name, rather than being mapped to a guess.
 */
const DIMENSION_LABELS: Readonly<Record<string, string>> = {
  cv_match: "CV match",
  target_alignment: "Target alignment",
  compensation: "Compensation",
  cultural_signals: "Cultural signals",
  red_flags: "Red flags",
};

/** The badge tone an evidence tier reads as. `unknown` never reads as bad. */
function evidenceTierTone(tier: string): "success" | "uncertain" | "neutral" {
  switch (tier) {
    case "supported":
      return "success";
    case "partial":
      return "uncertain";
    default:
      return "neutral";
  }
}

/**
 * The stored rubric, or none.
 *
 * The field is additive and a deployment that predates it serves jobs
 * without it; an absent list carries no rubric, which is the same
 * statement an empty one makes. Reading it straight off the payload
 * without this guard turned such a job into a screen that cannot render
 * at all, and a screen that crashes is worse than a screen that says
 * the analysis stored no dimensions.
 */
function dimensionScores(job: {
  fit_dimension_scores?: unknown;
}): readonly FitDimension[] {
  const stored = job.fit_dimension_scores;
  return Array.isArray(stored) ? (stored as readonly FitDimension[]) : [];
}

export function ReviewPage({ applicationId }: { applicationId: string }) {
  const detail = useApplicationDetail(applicationId);
  const answers = useAnswers(applicationId);
  const job = useJob(detail.data?.plan.job_id ?? null);
  const resumes = useResumeList();
  const facts = useCareerFacts();

  const [editing, setEditing] = useState<FieldPayload | null>(null);
  const [resumeId, setResumeId] = useState<string | null>(null);
  const [eeoLegal, setEeoLegal] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [preview, setPreview] = useState<SubmissionPreview | null>(null);
  const [previewPending, setPreviewPending] = useState(false);
  const [viewError, setViewError] = useState<string | null>(null);
  // What the last "Save draft" produced. The button used to fire the
  // write and say nothing either way, so a candidate could not tell a
  // saved draft from a refused one — and the refusal surfaced as an
  // unhandled rejection nobody saw.
  const [draftNotice, setDraftNotice] = useState<DraftNotice | null>(null);
  // The transition the candidate asked for by hand, and how the backend
  // answered it. Kept apart from `outcome`, which is the *submit*
  // outcome: a skipped application and a submitted one are different
  // facts and must not overwrite one another.
  const [transition, setTransition] = useState<TransitionNotice | null>(null);
  const [transitionRefusalText, setTransitionRefusalText] = useState<string | null>(null);

  const patch = usePatchAnswer(applicationId);
  const put = usePutAnswers(applicationId);
  const submit = useSubmitApplication(applicationId);
  const skip = useSkipApplication(applicationId);
  const retry = useRetryApplication(applicationId);

  const plan = detail.data?.plan ?? null;
  const searchString = useRouterState({ select: (state) => state.location.searchStr });
  const openedField = useRef<string | null>(null);
  useEffect(() => {
    const fieldId = new URLSearchParams(searchString).get("field_id");
    const field = plan?.fields.find((item) => item.field_id === fieldId);
    if (field && openedField.current !== field.field_id) {
      openedField.current = field.field_id;
      setEditing(field);
    }
  }, [plan, searchString]);
  const stored = useMemo(() => {
    const map = new Map<string, AnswerPayload>();
    for (const row of answers.data?.answers ?? []) {
      map.set(row.field_id, row);
    }
    return map;
  }, [answers.data]);

  const factList = facts.data;
  const factIndex = useMemo(() => {
    const map = new Map<string, CareerFact>();
    for (const fact of factList ?? []) map.set(fact.id, fact);
    return map;
  }, [factList]);

  const selectedResume = resumeId ?? plan?.resume_id ?? null;

  // A dry run's own word about itself. The status says the same thing, and
  // the two must agree: the field the API reports is what the run was asked
  // to do, and a screen rendered from it says "nothing was submitted" with
  // the run's own answer rather than inferring it from a status string.
  const dryRun = detail.data?.dry_run ?? false;

  // The checklist reads the resume the submit call will actually
  // attach, which is `resumeId ?? plan.resume_id` — the selection, not
  // the plan's own preference. A check computed from the plan would
  // refuse a resume the send path is perfectly willing to send.
  const checks = useMemo(
    () => (plan ? readinessChecks(plan, stored, selectedResume) : []),
    [plan, stored, selectedResume],
  );
  const eeoChosen = eeoLegal !== null;
  const ready = isReady(checks) && eeoChosen;
  // The same rules, per field: which rows of the table below are the
  // ones holding Submit shut. Derived beside the checklist rather than
  // re-stated, so a highlighted row is always a failing rule.
  const blocked = useMemo(
    () => (plan ? blockedFields(plan, stored) : new Map<string, string>()),
    [plan, stored],
  );
  // Exactly the backend's `SUBMITTING_MODES`, which is
  // `{REVIEW_AND_SUBMIT}` — one member. `AUTO_SUBMIT` used to be accepted
  // here, which offered a Submit button in a mode the server refuses with a
  // 422; and it is not an `OperationMode` at all, so no run can carry it.
  const modeAllowsSubmit = detail.data?.mode === "REVIEW_AND_SUBMIT";
  // An extra reason the button stays shut, never a weaker gate: a
  // status with no edge into `SUBMITTING` cannot be submitted whatever
  // the checklist says, so a ready application that was just skipped
  // must not still offer "Submit application".
  const statusAllowsSubmit = submitReachable(detail.data?.status ?? "");
  const maySubmit = ready && modeAllowsSubmit && statusAllowsSubmit;

  // Which of the two hand-asked transitions the state machine's table
  // allows from here. `submit` is deliberately not in this set: its
  // gate is the readiness checklist and the EEO disposition, not the
  // table, and it is unchanged by anything below.
  const affordances = useMemo(
    () => transitionAvailability(detail.data?.status ?? "", detail.data?.mode ?? ""),
    [detail.data?.status, detail.data?.mode],
  );

  if (detail.isPending) {
    return (
      <>
        <PageHeader title="Application review" description="Loading the application." />
        <LoadingState label="Loading the application" />
      </>
    );
  }

  if (detail.error) {
    return (
      <>
        <PageHeader
          title="Application review"
          description="The application could not be loaded."
        />
        <ErrorState error={detail.error} />
      </>
    );
  }

  if (!plan) return null;

  const draftAnswers = draftAnswersFor(plan, stored);

  const onTransition = async (event: TransitionEvent) => {
    setTransitionRefusalText(null);
    setTransition(null);
    try {
      // No reason is sent: a skip is a decision that needs no
      // justification, and a retry says only that the candidate wants
      // another go. Both endpoints accept `{}`.
      const response =
        event === "skip" ? await skip.mutateAsync({}) : await retry.mutateAsync({});
      setTransition(transitionNotice(response));
    } catch (error) {
      // The 422's own detail names the status or the mode it refused
      // on. Swallowing that into a generic message would leave the
      // candidate with nothing to act on.
      setTransitionRefusalText(
        error instanceof ApiProblem
          ? error.message
          : error instanceof Error
            ? error.message
            : "The request could not be sent.",
      );
    }
  };

  const loadSubmissionPreview = async () => {
    if (!maySubmit || !selectedResume || !eeoLegal || !modeAllowsSubmit) return;
    setOutcome(null);
    setPreviewPending(true);
    try {
      setPreview(await api.getSubmissionPreview(applicationId, selectedResume));
    } catch (error) {
      setOutcome({ kind: "refused", error });
    } finally {
      setPreviewPending(false);
    }
  };

  const onSubmit = async () => {
    if (!maySubmit || !selectedResume || !eeoLegal || !modeAllowsSubmit) return;
    if (!preview) return;
    setOutcome(null);
    try {
      const response = await submit.mutateAsync({
        approval: { approved: true, eeo_legal: eeoLegal, notes: "" },
        resumeId: selectedResume,
        previewToken: preview.preview_token,
      });
      setPreview(null);
      // `submitted` is the backend's own word for "the vendor
      // took it"; anything else came back without a confirmation
      // and is the candidate's to resolve.
      setOutcome(
        response.submitted
          ? { kind: "submitted" }
          : { kind: "uncertain", status: response.status },
      );
    } catch (error) {
      setOutcome({ kind: "refused", error });
      setPreview(null);
    }
  };

  return (
    <>
      <PageHeader
        title={job.data?.title ?? "Application review"}
        description="Review every answer and what it was derived from before anything is sent."
      />

      {detail.data && candidateAction(detail.data.status) ? (
        <div
          role="status"
          className="mb-4 rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
        >
          {candidateAction(detail.data.status)}
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <section
            aria-label="Job"
            className="rounded-lg border border-border-subtle p-4"
          >
            <h2 className="text-sm font-semibold">Job</h2>
            <p className="mt-1 text-sm">
              {job.data?.title ?? "The job this application targets"}
            </p>
            <p className="text-sm">{job.data?.company ?? "—"}</p>
            {/*
              The rest of what a candidate approves *on*: what the job
              pays, where it is, and how well it fits. All of it was
              already fetched for this screen and then thrown away,
              which left the review screen unable to answer the two
              questions a salary and a commute decide.

              Every value comes from the shared helpers, so "absent"
              stays absent rather than becoming a zero: no stated
              salary is "Salary not stated", and a posting nothing has
              scored is "Not scored yet".
            */}
            {job.data ? (
              <>
                <dl className="mt-2 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <dt className="text-secondary">Salary</dt>
                    <dd>{salaryLabel(job.data.salary)}</dd>
                    {salaryIsStale(job.data.salary) ? (
                      <StatusBadge status="uncertain">
                        Salary may be out of date
                      </StatusBadge>
                    ) : null}
                  </div>
                  <div className="flex gap-2">
                    <dt className="text-secondary">Location</dt>
                    <dd>{locationLabel(job.data.location)}</dd>
                  </div>
                  <div className="flex gap-2">
                    <dt className="text-secondary">Fit</dt>
                    <dd>{fitScoreLabel(job.data.fit_score)}</dd>
                  </div>
                </dl>
                {/*
                  The five dimensions behind that number, in the rubric's
                  own vocabulary: each dimension's score, the tier its
                  evidence earned, and the evidence or the gaps that
                  could move it. An analysis that carried no rubric says
                  so; inventing five zeroes for one that did not would be
                  a verdict nobody made.
                */}
                {dimensionScores(job.data).length > 0 ? (
                  <FitDimensions dimensions={dimensionScores(job.data)} />
                ) : (
                  <p className="mt-3 text-sm text-secondary">
                    The stored analysis carried no five-dimension rubric, so there is
                    nothing to show beside the score.
                  </p>
                )}
                {job.data.strengths.length > 0 ? (
                  <ul aria-label="Strengths" className="mt-2 flex flex-col gap-1 text-sm">
                    {job.data.strengths.map((strength) => (
                      <li key={strength}>✓ Strength: {strength}</li>
                    ))}
                  </ul>
                ) : null}
                {job.data.gaps.length > 0 ? (
                  <ul
                    aria-label="Potential gaps"
                    className="mt-2 flex flex-col gap-1 text-sm"
                  >
                    {job.data.gaps.map((gap) => (
                      <li key={gap}>⚠ Gap: {gap}</li>
                    ))}
                  </ul>
                ) : null}
              </>
            ) : null}
            <div className="mt-2 flex flex-wrap gap-2 text-xs">
              <StatusBadge status={statusTone(detail.data?.status ?? "")}>
                {formatStatus(detail.data?.status ?? "")}
              </StatusBadge>
              <StatusBadge status="neutral">
                {formatMode(detail.data?.mode ?? "")}
              </StatusBadge>
            </div>
            {job.isError ? (
              <p className="mt-2 text-xs text-secondary">
                The job record could not be loaded, so the company, title, salary,
                location and fit above are not shown.
              </p>
            ) : null}
          </section>

          <ResumeSelector
            resumes={resumes.data ?? []}
            value={selectedResume}
            onChange={setResumeId}
            onError={setViewError}
          />

          {editing ? (
            <AnswerEditor
              // Keyed by the field, so opening another row remounts the
              // editor instead of reusing the previous field's text.
              // The editor seeds its value once from the field it is
              // given, so an unkeyed instance kept A's text under B's
              // heading and then PATCHed it to B's answer id.
              key={editing.field_id}
              field={editing}
              persisted={stored.get(editing.field_id) ?? null}
              facts={factIndex}
              onCancel={() => setEditing(null)}
              onSave={async (value) => {
                const row = stored.get(editing.field_id);
                if (row) {
                  await patch.mutateAsync({ answerId: row.id, value });
                } else {
                  await put.mutateAsync({
                    ...draftAnswersFor(plan, stored),
                    [editing.field_id]: value,
                  });
                }
                setEditing(null);
              }}
            />
          ) : null}

          <Table aria-label="Application fields">
            <TableHeader>
              <TableRow>
                <TableHead>Question</TableHead>
                <TableHead>Answer and source</TableHead>
                <TableHead>Origin</TableHead>
                <TableHead>Change</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {plan.fields.map((field) => (
                <AnswerRow
                  key={field.field_id}
                  field={field}
                  persisted={stored.get(field.field_id) ?? null}
                  facts={factIndex}
                  editing={editing?.field_id === field.field_id}
                  onEdit={(target) => setEditing(target)}
                  blocked={blocked.get(field.field_id) ?? null}
                />
              ))}
            </TableBody>
          </Table>

          {editing ? null : (
            <p className="text-sm text-secondary">
              Every answer is editable. Editing one marks it as yours, so it is never sent
              as the model&apos;s claim.
            </p>
          )}

          {dryRun ? (
            <section aria-label="Dry run evidence">
              <h2 className="text-sm font-semibold">Dry run evidence</h2>
              <p className="mt-1 text-sm text-secondary">
                This run stopped here on purpose: the form was filled, the review page was
                screenshotted, and the submit control was never clicked. Nothing has been
                sent to the employer. Read the screenshots below, then use Retry to run it
                for real.
              </p>
              <div className="mt-3">
                <RunEvidence
                  screenshots={detail.data?.screenshots ?? []}
                  released={false}
                />
              </div>
            </section>
          ) : null}
        </div>

        <aside className="space-y-4">
          <ReadinessPanel checks={checks} ready={ready && modeAllowsSubmit} />
          <WarningsList warnings={plan.warnings} />

          <section
            aria-label="EEO and legal declarations"
            className="rounded-lg border border-border-subtle p-4"
          >
            <h2 className="text-sm font-semibold">EEO and legal declarations</h2>
            <p className="mt-1 text-sm text-secondary">
              These answers are yours alone. Nothing here is inferred, and &ldquo;prefer
              not to answer&rdquo; is a complete answer.
            </p>
            <RadioGroup
              className="mt-3 gap-2"
              value={eeoLegal ?? ""}
              onValueChange={setEeoLegal}
            >
              {EEO_OPTIONS.map((option) => (
                <div key={option.value} className="flex items-center gap-2">
                  <RadioGroupItem value={option.value} id={`eeo-${option.value}`} />
                  <Label htmlFor={`eeo-${option.value}`} className="text-sm">
                    {option.label}
                  </Label>
                </div>
              ))}
            </RadioGroup>
          </section>

          {!modeAllowsSubmit ? (
            <p role="status" className="text-sm text-secondary">
              This application runs in {formatMode(detail.data?.mode ?? "")} mode, which
              may not submit at all.
            </p>
          ) : null}

          {/*
            The readiness checklist above already names every failed check,
            so this alert lists only the blockers that are not checks: the
            EEO choice and a status the server refuses to submit from.
            Repeating the check details here said the same thing twice.
          */}
          {!maySubmit && (!eeoChosen || submitRefusal(detail.data?.status ?? "")) ? (
            <div
              role="alert"
              className="rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              <p className="font-semibold">Also needed before submit</p>
              <ul className="mt-1 list-disc pl-5">
                {eeoChosen ? null : <li>Choose your EEO and legal disposition.</li>}
                {submitRefusal(detail.data?.status ?? "") ? (
                  <li>{submitRefusal(detail.data?.status ?? "")}</li>
                ) : null}
              </ul>
            </div>
          ) : null}

          {viewError ? (
            <div
              role="alert"
              className="rounded-lg border border-status-danger p-4 text-sm"
            >
              {viewError}
            </div>
          ) : null}

          <OutcomeBanner outcome={outcome} />

          {draftNotice?.kind === "saved" ? (
            <p
              role="status"
              className="rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              Draft saved. Nothing has been submitted — the answers are stored for you to
              finish here.
            </p>
          ) : null}
          {draftNotice?.kind === "failed" ? (
            <DraftSaveFailure error={draftNotice.error} />
          ) : null}

          <StickyActionBar className="static -mx-4 -mt-2 border-t-0 px-0 lg:sticky lg:bottom-0 lg:mx-0 lg:mt-4 lg:border-t lg:px-0">
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => {
                  setOutcome(null);
                  setDraftNotice(null);
                  // Both outcomes are reported: a saved draft and a
                  // refused one are different facts, and a save the
                  // candidate cannot see the result of is a save they
                  // will make again.
                  put.mutate(draftAnswers, {
                    onSuccess: () => setDraftNotice({ kind: "saved" }),
                    onError: (error) => setDraftNotice({ kind: "failed", error }),
                  });
                }}
                disabled={put.isPending}
                className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
              >
                {put.isPending ? "Saving" : "Save draft"}
              </button>
              <Link
                to="/applications"
                className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover"
              >
                Cancel
              </Link>
              {affordances.skip !== "refused" ? (
                <button
                  type="button"
                  onClick={() => void onTransition("skip")}
                  disabled={skip.isPending}
                  className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
                >
                  {skip.isPending ? "Skipping…" : "Skip this application"}
                </button>
              ) : null}
              {affordances.retry !== "refused" ? (
                <button
                  type="button"
                  onClick={() => void onTransition("retry")}
                  disabled={retry.isPending}
                  className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
                >
                  {retry.isPending ? "Retrying…" : "Retry this application"}
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => void loadSubmissionPreview()}
                disabled={
                  !maySubmit || !selectedResume || submit.isPending || previewPending
                }
                className="rounded-md border border-status-action bg-status-action px-3 py-2 text-sm font-semibold text-primary disabled:cursor-not-allowed disabled:opacity-50"
              >
                {previewPending ? "Loading preview…" : "Submit application"}
              </button>
            </div>
          </StickyActionBar>
          <SubmissionPreviewDialog
            preview={preview}
            pending={submit.isPending}
            onClose={() => setPreview(null)}
            onConfirm={() => void onSubmit()}
          />

          {hiddenReasons(affordances, detail.data?.status ?? "", detail.data?.mode ?? "")
            .length > 0 ? (
            <section
              aria-label="Other actions"
              className="rounded-lg border border-border-subtle p-4 text-sm text-secondary"
            >
              <h2 className="text-sm font-semibold">Other actions</h2>
              {hiddenReasons(
                affordances,
                detail.data?.status ?? "",
                detail.data?.mode ?? "",
              ).map((line) => (
                <p key={line} role="status" className="mt-1">
                  {line}
                </p>
              ))}
            </section>
          ) : null}
          {affordances.retry === "unchanged" ? (
            <p className="mt-1 text-xs text-secondary">
              Retrying now would change nothing: the application is already{" "}
              {formatStatus(detail.data?.status ?? "")}, which is where a retry would
              leave it.
            </p>
          ) : null}

          {transitionRefusalText !== null ? (
            <TransitionRefusal detail={transitionRefusalText} />
          ) : null}
          <TransitionOutcome notice={transition} />
        </aside>
      </div>
    </>
  );
}

/* -------------------------------------------------------------------------- */

/**
 * Why a hand-asked transition is not offered here.
 *
 * A missing button with no sentence reads as a broken screen rather
 * than as a state machine with an opinion, so each absent control
 * states the status or the mode that made it impossible - one line
 * each, because the two refusals have two different causes and
 * joining them into a sentence would hide which was which. Only the
 * transition's own explanation is used: nothing here touches the
 * submit gate, which is a separate promise kept separately.
 */
function hiddenReasons(
  affordances: TransitionAvailability,
  status: string,
  mode: string,
): string[] {
  return (["skip", "retry"] as const)
    .filter((event) => affordances[event] === "refused")
    .map((event) => transitionRefusal(status, event, mode))
    .filter((line): line is string => line !== null);
}

/** Every answer the candidate currently stands behind, by field id. */
function draftAnswersFor(
  plan: NonNullable<StartResponse["plan"]>,
  stored: Map<string, AnswerPayload>,
): Record<string, string> {
  const draft: Record<string, string> = {};
  for (const field of plan.fields) {
    const value = stored.get(field.field_id)?.value ?? field.answer;
    if (value.trim().length > 0) draft[field.field_id] = value;
  }
  return draft;
}

type Outcome =
  | { kind: "submitted" }
  | { kind: "uncertain"; status: string }
  | { kind: "refused"; error: unknown };

/** What the last "Save draft" produced, in the backend's own terms. */
type DraftNotice = { kind: "saved" } | { kind: "failed"; error: unknown };

/**
 * Where the job is, or the fact that the posting never said.
 *
 * A posting may list no location, and a list of blank strings is the
 * same disclosure as none. "Location not stated" is an honest absent;
 * an empty `<dd>` reads as a rendering fault rather than as a fact
 * about the posting.
 */
function locationLabel(locations: readonly string[]): string {
  const stated = locations.filter((place) => place.trim().length > 0);
  return stated.length > 0 ? stated.join(", ") : "Location not stated";
}

/**
 * A refused save-draft, with everything the server chose to disclose.
 *
 * The `detail` is the reason, the `rule` is the policy that refused it
 * and the `trace_id` is what makes the failure findable afterwards;
 * dropping any of the three would leave the candidate with a failure
 * they can neither act on nor report.
 */
function DraftSaveFailure({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  return (
    <div
      role="alert"
      className="rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">The draft could not be saved</p>
      <p className="mt-1">
        {problem?.message ??
          (error instanceof Error ? error.message : "An unexpected error occurred.")}
      </p>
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

/**
 * What the submission produced, in the backend's own terms. An
 * uncertain outcome is never dressed as a success: no
 * confirmation came back, so the only honest statement is that
 * the candidate has to find out.
 */
function OutcomeBanner({ outcome }: { outcome: Outcome | null }) {
  if (outcome === null) return null;
  if (outcome.kind === "submitted") {
    return (
      <div
        role="status"
        className="rounded-lg border border-status-success bg-status-success-surface p-4 text-sm"
      >
        <p className="font-semibold">Submitted</p>
        <p className="mt-1">
          The vendor confirmed receipt. The confirmation text is kept with the
          application.
        </p>
      </div>
    );
  }
  if (outcome.kind === "uncertain") {
    return (
      <div
        role="alert"
        className="rounded-lg border border-status-uncertain bg-status-uncertain-surface p-4 text-sm"
      >
        <p className="font-semibold">Submission uncertain</p>
        <p className="mt-1">
          The form was submitted but no confirmation came back, so this is not recorded as
          applied. Confirm with the company whether they received it before applying
          again.
        </p>
      </div>
    );
  }
  const error = outcome.error;
  if (error instanceof ApiProblem) {
    return (
      <div
        role="alert"
        className="rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
      >
        <p className="font-semibold">The server refused this submission</p>
        <p className="mt-1">{error.message}</p>
        {error.rule ? (
          <p className="mt-1 text-xs text-muted-safe">
            Rule: <code>{error.rule}</code>
          </p>
        ) : null}
        {error.prompt ? <p className="mt-1">{error.prompt}</p> : null}
        {error.traceId ? (
          <p className="mt-1 text-xs text-muted-safe">
            Trace: <code>{error.traceId}</code>
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <div role="alert" className="rounded-lg border border-status-danger p-4 text-sm">
      <p className="font-semibold">The submission did not go through</p>
      <p className="mt-1">
        {error instanceof Error ? error.message : "An unexpected error occurred."}
      </p>
    </div>
  );
}

/**
 * The five dimensions behind the fit score, as the analysis stored
 * them.
 *
 * Each dimension carries its own score (the rubric's 1-5 judgment), the
 * tier its evidence earned, and the two lists that make the judgment
 * checkable: the evidence it traces to and the gaps that could move it.
 * The tier is the trust boundary, so it is rendered as a badge rather
 * than folded into the score — a dimension scored `unknown` on no
 * evidence is a different claim from one scored `supported`.
 */
function FitDimensions({ dimensions }: { dimensions: readonly FitDimension[] }) {
  return (
    <div className="mt-3">
      <h3 className="text-sm font-semibold">Fit dimensions</h3>
      <ul aria-label="Fit dimensions" className="mt-2 flex flex-col gap-3">
        {dimensions.map((dimension) => {
          const label = DIMENSION_LABELS[dimension.dimension] ?? dimension.dimension;
          return (
            <li key={dimension.dimension} className="text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{label}</span>
                <span className="text-secondary">{dimension.score} of 5</span>
                <StatusBadge status={evidenceTierTone(dimension.evidence_tier)}>
                  {dimension.evidence_tier}
                </StatusBadge>
              </div>
              {dimension.evidence.length > 0 ? (
                <ul aria-label={`${label} evidence`} className="mt-1 flex flex-col gap-1">
                  {dimension.evidence.map((item) => (
                    <li key={item}>✓ Evidence: {item}</li>
                  ))}
                </ul>
              ) : null}
              {dimension.gaps.length > 0 ? (
                <ul aria-label={`${label} gaps`} className="mt-1 flex flex-col gap-1">
                  {dimension.gaps.map((item) => (
                    <li key={item}>⚠ Gap check: {item}</li>
                  ))}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** The resume the application will attach, and a way to look at it. */
function ResumeSelector({
  resumes,
  value,
  onChange,
  onError,
}: {
  resumes: ResumeSummary[];
  value: string | null;
  onChange: (id: string) => void;
  onError: (message: string | null) => void;
}) {
  const [viewing, setViewing] = useState(false);

  const view = async () => {
    if (value === null) return;
    setViewing(true);
    onError(null);
    try {
      const selectedResume = resumes.find((resume) => resume.id === value);
      const pdf =
        selectedResume?.kind.toLowerCase() === "tailored"
          ? await api.getResumeFile(value)
          : await api.renderResumePdf(value);
      // The rendered PDF is opened, never logged and never read
      // into the page: the candidate looks at the document, the
      // agent does not.
      if (typeof URL.createObjectURL !== "function") {
        onError("This browser cannot open the rendered resume.");
        return;
      }
      const url = URL.createObjectURL(pdf);
      window.open(url, "_blank", "noopener,noreferrer");
      URL.revokeObjectURL(url);
    } catch (error) {
      onError(
        error instanceof ApiProblem
          ? `The resume could not be rendered: ${error.message}`
          : "The resume could not be rendered.",
      );
    } finally {
      setViewing(false);
    }
  };

  return (
    <section aria-label="Resume" className="rounded-lg border border-border-subtle p-4">
      <h2 className="text-sm font-semibold">Resume</h2>
      <div className="mt-2 flex flex-wrap items-end gap-3">
        <div className="w-64">
          {/* The section heading already names this control; a visible
              'Resume' label under a 'Resume' heading said it twice. The
              label stays for the control's accessible name. */}
          <Label htmlFor="review-resume" className="sr-only">
            Resume
          </Label>
          {/* Always controlled: `value ?? undefined` handed Radix an
              uncontrolled component, so the trigger could show a
              selection the application is not about to send. */}
          <Select value={value ?? ""} onValueChange={onChange}>
            <SelectTrigger id="review-resume">
              <SelectValue placeholder="No resume selected" />
            </SelectTrigger>
            <SelectContent>
              {resumes.map((resume) => (
                <SelectItem key={resume.id} value={resume.id}>
                  {resume.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <button
          type="button"
          onClick={() => void view()}
          disabled={value === null || viewing}
          className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          {viewing ? "Rendering" : "View resume"}
        </button>
      </div>
      <p className="mt-2 text-xs text-secondary">
        A tailored resume may reorder and emphasise facts already in your CV. It never
        introduces a claim you did not make.
      </p>
    </section>
  );
}

/**
 * The route wrapper. `$id` is the application under review, so
 * the screen takes it as a prop instead of reaching for the
 * router's params itself.
 */
export function ReviewRoute() {
  return (
    <ReviewPage applicationId={useApplicationId("/shell/applications/$id/review")} />
  );
}
