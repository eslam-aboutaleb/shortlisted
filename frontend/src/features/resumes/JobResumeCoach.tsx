import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ErrorState } from "@/components/ui/page-states";
import { api, type JobDetail } from "@/lib/api";

import {
  resumeCoachApi,
  type ResumeJobRating,
  type ResumeRequirementRating,
} from "./resume-coach-api";

const STALE_TIME = 30_000;

export function JobResumeCoach({ job }: { readonly job: JobDetail }) {
  const queryClient = useQueryClient();
  const resumes = useQuery({
    queryKey: ["resumes"],
    queryFn: () => api.listResumes(),
    staleTime: STALE_TIME,
  });
  const originals = (resumes.data ?? []).filter(
    (resume) => resume.kind.toLowerCase() === "original",
  );
  const [resumeId, setResumeId] = useState("");
  const [instructions, setInstructions] = useState("");
  const rating = useMutation({
    mutationFn: (selectedResumeId: string) =>
      resumeCoachApi.rate(selectedResumeId, job.id),
  });
  const tailor = useMutation({
    mutationFn: () => resumeCoachApi.tailor(resumeId, job.id, instructions),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["resumes"] });
    },
  });
  const tailoredResult = tailor.data;

  return (
    <section
      aria-labelledby="resume-coach-heading"
      className="mt-6 rounded-xl border border-border-subtle bg-surface p-4 sm:p-5"
    >
      <h2 id="resume-coach-heading" className="text-base font-semibold">
        CV fit and tailoring
      </h2>
      <p className="mt-1 text-sm text-secondary">
        Check which stated requirements your CV supports, then create a job-specific
        version. The score measures evidence in the document, not hiring probability.
      </p>
      <p className="mt-2 text-xs text-muted-safe">
        The selected CV and this job posting are sent to your configured AI provider.
        Tailoring is constrained to existing CV wording and includes claim checks; review
        the result before using it.
      </p>

      {resumes.isPending ? (
        <div
          role="status"
          aria-live="polite"
          className="flex items-center gap-3 rounded-lg border border-border-subtle bg-raised p-5 shadow-sm"
        >
          <span
            aria-hidden="true"
            className="h-2.5 w-2.5 shrink-0 rounded-full bg-accent motion-safe:animate-pulse"
          />
          <span className="text-sm font-medium text-secondary">
            Fetching your original CVs&hellip;
          </span>
        </div>
      ) : null}
      {resumes.error ? <ErrorState error={resumes.error} /> : null}
      {!resumes.isPending && !resumes.error && originals.length === 0 ? (
        <p className="mt-4 text-sm">
          Upload an original CV before rating or tailoring it.{" "}
          <Link to="/resumes" className="underline">
            Manage resumes
          </Link>
          .
        </p>
      ) : null}

      {originals.length > 0 ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-[minmax(12rem,1fr)_auto_auto] sm:items-end">
          <label className="grid gap-1 text-sm font-medium">
            CV to assess
            <select
              value={resumeId}
              disabled={rating.isPending || tailor.isPending}
              onChange={(event) => {
                setResumeId(event.target.value);
                rating.reset();
                tailor.reset();
              }}
              className="min-h-10 rounded-md border border-border bg-surface px-3 font-normal"
            >
              <option value="">Choose an original CV</option>
              {originals.map((resume) => (
                <option key={resume.id} value={resume.id}>
                  {resume.label || resume.filename}
                  {resume.is_scanned ? " (scanned; text unavailable)" : ""}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            disabled={
              !resumeId ||
              originals.find((item) => item.id === resumeId)?.is_scanned ||
              rating.isPending ||
              tailor.isPending
            }
            onClick={() => rating.mutate(resumeId)}
            className="min-h-10 rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            {rating.isPending ? "Assessing…" : "Rate CV fit"}
          </button>
          <button
            type="button"
            disabled={
              !resumeId ||
              originals.find((item) => item.id === resumeId)?.is_scanned ||
              tailor.isPending ||
              rating.isPending
            }
            onClick={() => tailor.mutate()}
            className="min-h-10 rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            {tailor.isPending ? "Tailoring…" : "Create tailored CV"}
          </button>
        </div>
      ) : null}

      {originals.length > 0 ? (
        <label className="mt-3 grid gap-1 text-sm">
          Optional tailoring instructions
          <textarea
            value={instructions}
            onChange={(event) => setInstructions(event.target.value.slice(0, 2000))}
            maxLength={2000}
            rows={2}
            placeholder="For example: prioritize backend experience and keep the summary concise."
            className="rounded-md border border-border bg-surface px-3 py-2 text-sm"
          />
        </label>
      ) : null}

      {rating.error ? (
        <div className="mt-4">
          <ErrorState error={rating.error} />
        </div>
      ) : null}
      {rating.data ? <RatingResult rating={rating.data} /> : null}
      {tailor.error ? (
        <div className="mt-4">
          <ErrorState error={tailor.error} />
        </div>
      ) : null}
      {tailoredResult ? (
        <TailoredResult
          result={tailoredResult}
          onDownload={async () => {
            const blob = await resumeCoachApi.download(tailoredResult.resume_id);
            const url = URL.createObjectURL(blob);
            const anchor = document.createElement("a");
            anchor.href = url;
            anchor.download = tailoredResult.filename;
            anchor.click();
            URL.revokeObjectURL(url);
          }}
        />
      ) : null}
    </section>
  );
}

function RatingResult({ rating }: { readonly rating: ResumeJobRating }) {
  return (
    <div className="mt-5 border-t border-border-subtle pt-4" aria-live="polite">
      <h3 className="font-semibold">
        {rating.score === null
          ? "CV evidence review"
          : `CV evidence coverage: ${rating.score}/100`}
      </h3>
      <p className="mt-1 text-sm text-secondary">{rating.summary}</p>
      <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {rating.required_coverage !== null ? (
          <span>Required criteria: {rating.required_coverage}% evidenced</span>
        ) : null}
        {rating.preferred_coverage !== null ? (
          <span>Preferred criteria: {rating.preferred_coverage}% evidenced</span>
        ) : null}
      </div>
      {rating.requirements.length ? (
        <ul className="mt-3 grid gap-3">
          {rating.requirements.map((item) => (
            <RequirementRow key={item.id} item={item} />
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function RequirementRow({ item }: { readonly item: ResumeRequirementRating }) {
  const label = {
    supported: "Evidence found",
    partial: "Partly evidenced",
    not_found: "Not shown in this CV",
    unclear: "Needs review",
  }[item.status];
  return (
    <li className="rounded-md border border-border-subtle p-3 text-sm">
      <div className="flex flex-wrap justify-between gap-2">
        <span className="font-medium">{item.text}</span>
        <span className="text-secondary">{label}</span>
      </div>
      {item.evidence_quote ? (
        <blockquote className="mt-2 border-l-2 border-border pl-3 text-secondary">
          “{item.evidence_quote}”
        </blockquote>
      ) : null}
      <p className="mt-2">{item.explanation}</p>
      {item.recommendation ? (
        <p className="mt-1 text-secondary">Suggestion: {item.recommendation}</p>
      ) : null}
    </li>
  );
}

function TailoredResult({
  result,
  onDownload,
}: {
  readonly result: {
    resume_id: string;
    label: string;
    filename: string;
    tailored_text: string;
    rationale: string;
    ats_report: Record<string, unknown>;
  };
  readonly onDownload: () => Promise<void>;
}) {
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const atsSafe = result.ats_report.valid === true;
  return (
    <div className="mt-5 border-t border-border-subtle pt-4" aria-live="polite">
      <h3 className="font-semibold">Tailored CV created</h3>
      <p className="mt-1 text-sm text-secondary">
        {result.label}. It is saved in your resume library and can now be chosen when
        preparing this application. ATS format check:{" "}
        {atsSafe ? "passed" : "not confirmed"}.
      </p>
      {result.rationale ? <p className="mt-2 text-sm">{result.rationale}</p> : null}
      <button
        type="button"
        onClick={() => {
          setDownloadError(null);
          void onDownload().catch((cause: unknown) => {
            setDownloadError(
              cause instanceof Error ? cause.message : "The PDF could not be downloaded.",
            );
          });
        }}
        className="mt-3 rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-sunken"
      >
        Download ATS-checked PDF
      </button>
      {downloadError ? (
        <p role="alert" className="mt-2 text-sm text-status-danger">
          {downloadError}
        </p>
      ) : null}
      <details className="mt-3">
        <summary className="cursor-pointer text-sm font-medium">
          Review tailored CV text
        </summary>
        <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap rounded-md bg-surface-sunken p-3 text-xs">
          {result.tailored_text}
        </pre>
      </details>
    </div>
  );
}
