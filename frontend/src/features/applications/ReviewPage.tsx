/**
 * The application review screen (spec §41, §53).
 *
 * The agent has filled an ATS form; this is where a person
 * decides whether it is sent. Three properties are structural
 * rather than cosmetic, and the tests below hold each of them:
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

import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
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
  ResumeSummary,
  StartResponse,
} from "@/lib/api";

import { AnswerEditor } from "./AnswerEditor";
import { AnswerRow } from "./AnswerRow";
import { ReadinessPanel } from "./ReadinessPanel";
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
  useSubmitApplication,
} from "./queries";
import {
  candidateAction,
  formatMode,
  formatStatus,
  isReady,
  readinessChecks,
  statusTone,
} from "./types";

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
  const [viewError, setViewError] = useState<string | null>(null);

  const patch = usePatchAnswer(applicationId);
  const put = usePutAnswers(applicationId);
  const submit = useSubmitApplication(applicationId);

  const plan = detail.data?.plan ?? null;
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

  const checks = useMemo(
    () => (plan ? readinessChecks(plan, stored) : []),
    [plan, stored],
  );
  const eeoChosen = eeoLegal !== null;
  const ready = isReady(checks) && eeoChosen;
  const blocking = checks.filter((check) => !check.passed);
  const modeAllowsSubmit =
    plan !== null &&
    (detail.data?.mode === "REVIEW_AND_SUBMIT" || detail.data?.mode === "AUTO_SUBMIT");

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

  const onSubmit = async () => {
    if (!ready || !selectedResume || !eeoLegal || !modeAllowsSubmit) return;
    setOutcome(null);
    try {
      const response = await submit.mutateAsync({
        approval: { approved: true, eeo_legal: eeoLegal, notes: "" },
        resumeId: selectedResume,
      });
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
                The job record could not be loaded, so the company and title above are not
                shown.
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

          {!ready ? (
            <div
              role="alert"
              className="rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              <p className="font-semibold">Not ready to submit</p>
              <ul className="mt-1 list-disc pl-5">
                {blocking.map((check) => (
                  <li key={check.id}>{check.detail}</li>
                ))}
                {eeoChosen ? null : <li>Choose your EEO and legal disposition.</li>}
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

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => {
                setOutcome(null);
                void put.mutateAsync(draftAnswers);
              }}
              disabled={put.isPending}
              className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
            >
              Save draft
            </button>
            <Link
              to="/applications"
              className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover"
            >
              Cancel
            </Link>
            <button
              type="button"
              onClick={() => void onSubmit()}
              disabled={!ready || !modeAllowsSubmit || submit.isPending}
              className="rounded-md border border-status-action bg-status-action px-3 py-2 text-sm font-semibold text-primary disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submit.isPending ? "Submitting" : "Submit application"}
            </button>
          </div>
        </aside>
      </div>
    </>
  );
}

/* -------------------------------------------------------------------------- */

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
      const pdf = await api.renderResumePdf(value);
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
          <Label htmlFor="review-resume" className="text-sm">
            Resume
          </Label>
          <Select value={value ?? undefined} onValueChange={onChange}>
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
  return <ReviewPage applicationId={useApplicationId("/shell/applications/$id/review")} />;
}
