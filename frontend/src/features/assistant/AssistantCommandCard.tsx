import { useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type JobSummary, type SettingsResponse } from "@/lib/api";
import { isLinkedInApplication } from "@/features/jobs/state";
import { resumeCoachApi } from "@/features/resumes/resume-coach-api";

import type { AssistantCommand, AssistantPage } from "./conversations";

const PAGE_LABELS: Record<AssistantPage, string> = {
  dashboard: "Dashboard",
  jobs: "Jobs",
  applications: "Applications",
  analytics: "Analytics",
  profile: "Profile",
  resumes: "Resumes",
  "answer-bank": "Answer bank",
  settings: "Settings",
};

const JOB_ACTIONS = new Set<AssistantCommand["action"]>([
  "open_job",
  "shortlist_job",
  "mark_not_interested",
  "prepare_application",
  "auto_fill_application",
  "rate_resume",
  "tailor_resume",
]);

type CommandLink = { label: string; href: string };

export function AssistantCommandCard({
  command,
  result,
  resultLink,
  searchSettings,
  onComplete,
  onNavigate,
  onOpenJob,
}: {
  command: AssistantCommand;
  result?: string;
  resultLink?: CommandLink;
  searchSettings: SettingsResponse;
  onComplete: (result: string, link?: CommandLink) => void;
  onNavigate: (page: AssistantPage) => void;
  onOpenJob: (jobId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [selectedJobId, setSelectedJobId] = useState("");
  const [resumeId, setResumeId] = useState("");
  const [instructions, setInstructions] = useState(command.instructions ?? "");
  const [filtersConfirmed, setFiltersConfirmed] = useState(false);
  const [yoloAutoSubmit, setYoloAutoSubmit] = useState(false);
  const yoloSubmitKey = useRef<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const needsJob = JOB_ACTIONS.has(command.action);
  const jobs = useQuery({
    queryKey: ["assistant-command-jobs", command.target_query],
    queryFn: () => api.listJobs({ search: command.target_query ?? "", limit: "8" }),
    enabled: needsJob && Boolean(command.target_query),
    staleTime: 15_000,
  });
  const needsResume =
    command.action === "rate_resume" || command.action === "tailor_resume";
  const resumes = useQuery({
    queryKey: ["resumes"],
    queryFn: () => api.listResumes(),
    enabled: needsResume,
    staleTime: 30_000,
  });
  const originals = (resumes.data ?? []).filter(
    (resume) => resume.kind.toLowerCase() === "original" && !resume.is_scanned,
  );
  const selectedJob = jobs.data?.items.find((job) => job.id === selectedJobId);
  const linkedIn = selectedJob ? isLinkedInApplication(selectedJob) : false;
  const completed = Boolean(result);

  const execute = async () => {
    setPending(true);
    setError(null);
    let yoloApplicationId: string | null = null;
    try {
      switch (command.action) {
        case "navigate": {
          if (!command.page) throw new Error("The destination page was not specified.");
          onNavigate(command.page);
          onComplete(`Opening ${PAGE_LABELS[command.page]}.`);
          return;
        }
        case "start_discovery": {
          const started = await api.startSearch({
            idempotency_key: `assistant:${createRequestId()}`,
          });
          await Promise.all([
            queryClient.invalidateQueries({ queryKey: ["jobs"] }),
            queryClient.invalidateQueries({ queryKey: ["discovery-runs"] }),
            queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] }),
          ]);
          onComplete(
            started.replayed
              ? "A discovery run using your saved filters is already in progress."
              : "Discovery started with your saved filters. New matches will appear on Jobs.",
          );
          return;
        }
        case "open_job": {
          const job = requireSelectedJob(selectedJob);
          onOpenJob(job.id);
          onComplete(`Opening ${job.title} at ${job.company}.`);
          return;
        }
        case "shortlist_job": {
          const job = requireSelectedJob(selectedJob);
          await api.shortlistJob(job.id);
          await invalidateJobData(queryClient, job.id);
          onComplete(`Added ${job.title} at ${job.company} to your shortlist.`);
          return;
        }
        case "mark_not_interested": {
          const job = requireSelectedJob(selectedJob);
          // A model-generated paraphrase is not reliable enough to persist as
          // a reason the candidate personally gave.
          await api.markNotInterested(job.id);
          await invalidateJobData(queryClient, job.id);
          onComplete(`Marked ${job.title} at ${job.company} as not interested.`);
          return;
        }
        case "prepare_application": {
          const job = requireSelectedJob(selectedJob);
          const prepared = await api.prepareApplication({
            job_id: job.id,
            url: job.apply_url ?? job.url,
            mode: "PREPARE_ONLY",
            idempotency_key: `assistant-prepare:${job.id}`,
          });
          await queryClient.invalidateQueries({ queryKey: ["applications"] });
          onComplete(
            `Prepared an application for ${job.title} at ${job.company}. Review its plan before continuing.`,
            applicationLink(prepared.application_id, "Review application"),
          );
          return;
        }
        case "auto_fill_application": {
          const job = requireSelectedJob(selectedJob);
          if (isLinkedInApplication(job)) {
            throw new Error(
              "This posting is on LinkedIn, where browser automation is blocked. You can open it and apply there manually.",
            );
          }
          const prepared = await api.prepareApplication({
            job_id: job.id,
            url: job.apply_url ?? job.url,
            mode: "REVIEW_AND_SUBMIT",
            idempotency_key: `assistant-auto-fill:${job.id}`,
          });
          yoloApplicationId = prepared.application_id;
          const started = await api.startApplication(prepared.application_id);
          if (yoloAutoSubmit && !started.pause) {
            const needsPersonalDecision = started.plan.fields.some(
              (field) =>
                ["SALARY", "EEO", "LEGAL", "WORK_AUTHORIZATION", "SPONSORSHIP"].includes(
                  field.category.toUpperCase(),
                ) ||
                /salary|compensation|expected pay|visa|work authorization|sponsorship/i.test(
                  `${field.label} ${field.category}`,
                ),
            );
            if (needsPersonalDecision) {
              await Promise.all([
                queryClient.invalidateQueries({ queryKey: ["applications"] }),
                queryClient.invalidateQueries({
                  queryKey: ["application", prepared.application_id],
                }),
              ]);
              onComplete(
                `YOLO mode stopped for ${job.title} at ${job.company}. It asks for a salary, demographic, legal, work authorization, or sponsorship decision, so it has not been submitted. Review those questions first.`,
                applicationLink(prepared.application_id, "Review application", "review"),
              );
              return;
            }
            const approval = {
              approved: true,
              eeo_legal: "skipped",
              source: "assistant_yolo" as const,
              notes:
                "Assistant YOLO mode: candidate opted into automatic submission for this selected posting.",
            };
            await api.approveApplication(prepared.application_id, approval);
            const submitKey =
              yoloSubmitKey.current ??
              `assistant-yolo:${prepared.application_id}:${createRequestId()}`;
            yoloSubmitKey.current = submitKey;
            const submitted = await api.submitApplication(
              prepared.application_id,
              { approval, resume_id: null },
              submitKey,
            );
            await Promise.all([
              queryClient.invalidateQueries({ queryKey: ["applications"] }),
              queryClient.invalidateQueries({
                queryKey: ["application", prepared.application_id],
              }),
              queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] }),
            ]);
            if (submitted.submitted) {
              onComplete(
                submitted.duplicate
                  ? `The application for ${job.title} at ${job.company} was already submitted. No second submission was made.`
                  : `YOLO mode submitted the application for ${job.title} at ${job.company}. ${submitted.confirmation ? "The employer confirmation was recorded." : "The submission status is recorded."}`,
                applicationLink(prepared.application_id, "View application", "review"),
              );
              return;
            }
            onComplete(
              `The application for ${job.title} at ${job.company} was not submitted. Review the application to see what needs attention.`,
              applicationLink(prepared.application_id, "Review application", "review"),
            );
            return;
          }
          await Promise.all([
            queryClient.invalidateQueries({ queryKey: ["applications"] }),
            queryClient.invalidateQueries({
              queryKey: ["application", prepared.application_id],
            }),
            queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] }),
          ]);
          const view = started.pause ? "browser" : "review";
          onComplete(
            started.pause
              ? `The application for ${job.title} needs your input in the browser. It has not been submitted.`
              : yoloAutoSubmit
                ? `The application for ${job.title} was not auto-submitted. Review it before continuing.`
                : `The application for ${job.title} is ready for your review. It has not been submitted.`,
            applicationLink(
              prepared.application_id,
              started.pause ? "Continue in browser" : "Review application",
              view,
            ),
          );
          return;
        }
        case "rate_resume": {
          const job = requireSelectedJob(selectedJob);
          if (!resumeId) throw new Error("Choose an original CV first.");
          const rating = await resumeCoachApi.rate(resumeId, job.id);
          await queryClient.invalidateQueries({ queryKey: ["resumes"] });
          const score = rating.score === null ? "not available" : `${rating.score}/100`;
          const required = rating.required_coverage;
          onComplete(
            `${rating.job_title} at ${rating.company}: CV fit score ${score}.${required === null ? "" : ` Required coverage: ${Math.round(required)}%.`} ${rating.summary}`,
          );
          return;
        }
        case "tailor_resume": {
          const job = requireSelectedJob(selectedJob);
          if (!resumeId) throw new Error("Choose an original CV first.");
          const tailored = await resumeCoachApi.tailor(
            resumeId,
            job.id,
            instructions.trim() ||
              "Emphasize the strongest evidence for this job without adding facts.",
          );
          await queryClient.invalidateQueries({ queryKey: ["resumes"] });
          onComplete(
            `Created ${tailored.label}. The claim and ATS checks are available with your resumes; review the tailored document before using it. ${tailored.rationale}`,
            { label: "Open resumes", href: "/resumes" },
          );
          return;
        }
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The requested action failed.");
      if (yoloAutoSubmit && yoloApplicationId) {
        void queryClient.invalidateQueries({ queryKey: ["applications"] });
        void queryClient.invalidateQueries({
          queryKey: ["application", yoloApplicationId],
        });
        onComplete(
          "YOLO mode did not confirm a submission. Inspect this application before retrying.",
          applicationLink(yoloApplicationId, "Inspect application status", "review"),
        );
      }
    } finally {
      setPending(false);
    }
  };

  return (
    <section
      aria-label="Assistant action"
      className="mt-3 rounded-xl border border-accent/30 bg-raised p-4 shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">{actionLabel(command)}</h3>
          <p className="mt-1 text-xs leading-5 text-secondary">
            {actionDescription(command)}
          </p>
        </div>
        {completed ? (
          <span className="rounded-full bg-status-success/10 px-2.5 py-1 text-xs font-medium text-primary">
            Completed
          </span>
        ) : null}
      </div>

      {needsJob && !completed ? (
        <div className="mt-3 space-y-2">
          <p className="text-xs font-medium text-secondary">
            Select the exact posting for “{command.target_query}”
          </p>
          {jobs.isPending ? (
            <p className="text-xs text-secondary">Finding matching jobs…</p>
          ) : null}
          {jobs.error ? (
            <p role="alert" className="text-xs text-status-danger">
              {jobs.error.message}
            </p>
          ) : null}
          {jobs.data?.items.length === 0 ? (
            <p className="text-xs text-secondary">
              No matching saved jobs were found. Run discovery or refine the job title.
            </p>
          ) : null}
          <div className="grid gap-2 sm:grid-cols-2">
            {(jobs.data?.items ?? []).map((job) => (
              <JobOption
                key={job.id}
                job={job}
                selected={selectedJobId === job.id}
                onSelect={() => {
                  setSelectedJobId(job.id);
                  setYoloAutoSubmit(false);
                  yoloSubmitKey.current = null;
                }}
              />
            ))}
          </div>
        </div>
      ) : null}

      {command.action === "start_discovery" && !completed ? (
        <div className="mt-3 rounded-lg border border-border-subtle bg-surface-sunken p-3">
          <p className="text-xs font-semibold">Filters that will be used</p>
          <dl className="mt-2 grid gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
            <FilterLine
              label="Roles"
              value={displayValues(searchSettings.included_roles)}
            />
            <FilterLine
              label="Excluded roles"
              value={displayValues(searchSettings.excluded_roles)}
            />
            <FilterLine
              label="Locations"
              value={displayValues(searchSettings.locations)}
            />
            <FilterLine
              label="Seniority"
              value={displayValues(searchSettings.seniority_levels)}
            />
            <FilterLine label="Remote" value={prettyValue(searchSettings.remote_scope)} />
            <FilterLine
              label="Employment"
              value={displayValues(searchSettings.employment_types)}
            />
            <FilterLine
              label="Skills"
              value={displayValues(searchSettings.technologies)}
            />
            <FilterLine
              label="Industries"
              value={displayValues(searchSettings.industries)}
            />
            <FilterLine
              label="Languages"
              value={displayValues(searchSettings.languages)}
            />
            <FilterLine
              label="Preferred companies"
              value={formatCompanies(searchSettings.preferred_companies)}
            />
            <FilterLine label="Age limit" value={`${searchSettings.max_age_days} days`} />
            <FilterLine
              label="Minimum experience"
              value={`${searchSettings.min_experience_years} years`}
            />
            <FilterLine
              label="Excluded companies"
              value={formatCompanies(searchSettings.excluded_companies)}
            />
            <FilterLine
              label="Salary floor"
              value={formatSalaryFloors(searchSettings.salary_floors)}
            />
            <FilterLine
              label="Disclosed salary required"
              value={searchSettings.require_disclosed_salary ? "Yes" : "No"}
            />
            <FilterLine
              label="Complexity ceiling"
              value={prettyValue(searchSettings.complexity_ceiling)}
            />
            <FilterLine
              label="Role aliases"
              value={displayValues(Object.values(searchSettings.role_aliases))}
            />
            <FilterLine
              label="Maximum results per run"
              value={String(searchSettings.limits.discover)}
            />
          </dl>
          <label className="mt-3 flex items-start gap-2 text-xs leading-5">
            <input
              type="checkbox"
              checked={filtersConfirmed}
              onChange={(event) => setFiltersConfirmed(event.target.checked)}
              className="mt-1 accent-accent"
            />
            I reviewed these saved filters and want to start discovery.
          </label>
        </div>
      ) : null}

      {needsResume && !completed ? (
        <label className="mt-3 grid gap-1 text-xs font-medium text-secondary">
          Original CV
          <select
            value={resumeId}
            onChange={(event) => setResumeId(event.target.value)}
            disabled={resumes.isPending || pending}
            className="min-h-10 rounded-lg border border-border bg-raised px-3 text-sm text-primary"
          >
            <option value="">Choose an original CV</option>
            {originals.map((resume) => (
              <option key={resume.id} value={resume.id}>
                {resume.label || resume.filename}
              </option>
            ))}
          </select>
          {resumes.error ? <span role="alert">{resumes.error.message}</span> : null}
          {!resumes.isPending && originals.length === 0 ? (
            <span>
              No readable original CV is available. Upload or replace one on Resumes.
            </span>
          ) : null}
        </label>
      ) : null}

      {command.action === "tailor_resume" && !completed ? (
        <label className="mt-3 grid gap-1 text-xs font-medium text-secondary">
          Tailoring direction
          <textarea
            rows={2}
            maxLength={500}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            className="rounded-lg border border-border bg-raised px-3 py-2 text-sm text-primary"
          />
          <span className="font-normal">
            The tailored version uses existing CV facts. Review it before applying.
          </span>
        </label>
      ) : null}

      {command.action === "auto_fill_application" &&
      selectedJob &&
      linkedIn &&
      !completed ? (
        <p
          role="status"
          className="mt-3 rounded-lg bg-surface-sunken p-3 text-xs text-secondary"
        >
          Browser automation is blocked for LinkedIn. Open the posting to apply manually.
        </p>
      ) : null}

      {command.action === "auto_fill_application" &&
      selectedJob &&
      !linkedIn &&
      !completed ? (
        <label className="mt-3 flex cursor-pointer items-start gap-3 rounded-lg border border-status-danger/40 bg-status-danger-surface p-3">
          <input
            type="checkbox"
            checked={yoloAutoSubmit}
            onChange={(event) => setYoloAutoSubmit(event.target.checked)}
            disabled={pending}
            className="mt-1 accent-accent"
          />
          <span className="text-xs leading-5">
            <span className="block font-semibold text-primary">
              YOLO mode: auto-submit this application
            </span>
            <span className="mt-1 block text-secondary">
              This authorizes submission for this posting when the form is ready. If it
              pauses for input or asks about salary, demographics, legal terms, work
              authorization, or sponsorship, it stops so you can review it.
            </span>
          </span>
        </label>
      ) : null}

      {error ? (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-status-danger bg-status-danger-surface p-3 text-xs"
        >
          {error}
        </p>
      ) : null}

      {result ? (
        <div className="mt-3 rounded-lg bg-surface-sunken p-3 text-sm">
          <p>{result}</p>
          {resultLink ? (
            <Link
              to={resultLink.href}
              className="mt-2 inline-flex font-medium text-primary underline underline-offset-2"
            >
              {resultLink.label}
            </Link>
          ) : null}
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={
              !canExecute(
                command,
                selectedJob,
                resumeId,
                linkedIn,
                pending,
                jobs.isPending,
                resumes.isPending,
                filtersConfirmed,
              )
            }
            onClick={() => void execute()}
            className="rounded-lg bg-accent px-3 py-2 text-xs font-semibold text-white hover:brightness-95 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {pending
              ? "Working…"
              : command.action === "auto_fill_application" && yoloAutoSubmit
                ? "Fill & submit automatically"
                : actionButtonLabel(command)}
          </button>
          {command.action === "auto_fill_application" ? (
            <span className="text-xs text-secondary">
              {yoloAutoSubmit
                ? "One selected posting only. Uncheck YOLO mode to stop for review."
                : "Stops at your review. Enable YOLO mode to submit this selected posting when ready."}
            </span>
          ) : null}
        </div>
      )}
    </section>
  );
}

function JobOption({
  job,
  selected,
  onSelect,
}: {
  job: JobSummary;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      className={[
        "rounded-lg border p-3 text-left transition",
        selected
          ? "border-accent bg-accent-subtle"
          : "border-border-subtle hover:bg-surface-sunken",
      ].join(" ")}
    >
      <span className="block text-sm font-semibold text-primary">{job.title}</span>
      <span className="mt-1 block text-xs text-secondary">
        {job.company}
        {job.location.length ? ` · ${job.location.join(", ")}` : ""}
      </span>
    </button>
  );
}

function canExecute(
  command: AssistantCommand,
  job: JobSummary | undefined,
  resumeId: string,
  linkedIn: boolean,
  pending: boolean,
  jobsPending: boolean,
  resumesPending: boolean,
  filtersConfirmed: boolean,
): boolean {
  if (pending || (JOB_ACTIONS.has(command.action) && (!job || jobsPending))) return false;
  if (
    (command.action === "rate_resume" || command.action === "tailor_resume") &&
    (!resumeId || resumesPending)
  ) {
    return false;
  }
  if (command.action === "start_discovery" && !filtersConfirmed) return false;
  return command.action !== "auto_fill_application" || !linkedIn;
}

function FilterLine({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 gap-1">
      <dt className="shrink-0 font-medium text-secondary">{label}:</dt>
      <dd className="min-w-0 break-words text-primary">{value}</dd>
    </div>
  );
}

function displayValues(values: readonly string[]): string {
  return values.length > 0 ? values.join(", ") : "Any";
}

function formatCompanies(filter: SettingsResponse["excluded_companies"]): string {
  return `${displayValues(filter.names)} · ${prettyValue(filter.mode)}`;
}

function formatSalaryFloors(floors: SettingsResponse["salary_floors"]): string {
  const entries = Object.entries(floors);
  return entries.length > 0
    ? entries.map(([period, amount]) => `${period} ${amount}`).join(", ")
    : "No minimum";
}

function prettyValue(value: string): string {
  return value.replaceAll("_", " ");
}

function requireSelectedJob(job: JobSummary | undefined): JobSummary {
  if (!job) throw new Error("Select the exact job posting before continuing.");
  return job;
}

async function invalidateJobData(
  client: ReturnType<typeof useQueryClient>,
  jobId: string,
): Promise<void> {
  await Promise.all([
    client.invalidateQueries({ queryKey: ["jobs"] }),
    client.invalidateQueries({ queryKey: ["job", jobId] }),
    client.invalidateQueries({ queryKey: ["dashboard-summary"] }),
  ]);
}

function applicationLink(
  applicationId: string,
  label: string,
  view: "review" | "browser" = "review",
): CommandLink | undefined {
  if (!/^[A-Za-z0-9_-]+$/.test(applicationId)) return undefined;
  return { label, href: `/applications/${applicationId}/${view}` };
}

function actionLabel(command: AssistantCommand): string {
  switch (command.action) {
    case "navigate":
      return `Open ${command.page ? PAGE_LABELS[command.page] : "page"}`;
    case "start_discovery":
      return "Start job discovery";
    case "open_job":
      return "Open a job posting";
    case "shortlist_job":
      return "Shortlist a job";
    case "mark_not_interested":
      return "Update job preference";
    case "prepare_application":
      return "Prepare application";
    case "auto_fill_application":
      return "Fill application";
    case "rate_resume":
      return "Rate CV fit";
    case "tailor_resume":
      return "Tailor CV for this job";
  }
}

function actionDescription(command: AssistantCommand): string {
  switch (command.action) {
    case "navigate":
      return "Open the selected area of your job search workspace.";
    case "start_discovery":
      return "Runs one discovery search using your currently saved filters.";
    case "open_job":
      return "Choose the exact posting to open its details, fit analysis, and application tools.";
    case "shortlist_job":
      return "Choose the exact posting to add to your shortlist.";
    case "mark_not_interested":
      return "Choose the exact posting to remove it from your recommendations.";
    case "prepare_application":
      return "Creates a draft plan. Review it before you continue.";
    case "auto_fill_application":
      return (
        "Fills one selected supported application. By default it stops for review; " +
        "optional YOLO mode submits it when ready."
      );
    case "rate_resume":
      return "Compare an original CV with the selected job's stated requirements.";
    case "tailor_resume":
      return "Create a fact-checked CV version for one selected job.";
  }
}

function actionButtonLabel(command: AssistantCommand): string {
  switch (command.action) {
    case "navigate":
      return "Open page";
    case "start_discovery":
      return "Start discovery";
    case "open_job":
      return "Open job details";
    case "shortlist_job":
      return "Add to shortlist";
    case "mark_not_interested":
      return "Mark not interested";
    case "prepare_application":
      return "Prepare draft";
    case "auto_fill_application":
      return "Fill to review";
    case "rate_resume":
      return "Rate CV fit";
    case "tailor_resume":
      return "Create tailored CV";
  }
}

function createRequestId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now()}-${Math.random().toString(16).slice(2)}`
  );
}
