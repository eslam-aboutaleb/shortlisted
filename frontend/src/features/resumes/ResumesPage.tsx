/**
 * Resumes (spec §26, §27).
 *
 * The original CV and the tailored versions generated per
 * application. The distinction the page has to keep sharp is
 * kind: an ORIGINAL is what the candidate uploaded and is never
 * rewritten, a VARIANT is a real document the candidate can
 * read, and a TAILORED version was produced for one application.
 *
 * The immutability of the original is a truthfulness property,
 * not a UI preference, so the page states it rather than
 * offering an edit it would have to refuse.
 */

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { ApiProblem, api, type ResumeSummary } from "@/lib/api";

import { ReadinessNotice } from "@/features/shared/ReadinessNotice";

const RESOURCE_STALE_MS = 30_000;

const KIND_LABELS: Record<string, string> = {
  ORIGINAL: "Your original upload",
  VARIANT: "Variant",
  TAILORED: "Tailored for one application",
};

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

function useResumes() {
  return useQuery({
    queryKey: ["resumes"],
    queryFn: () => api.listResumes(),
    staleTime: RESOURCE_STALE_MS,
  });
}

export function ResumesPage() {
  const resumes = useResumes();
  const [notice, setNotice] = useState<string | null>(null);

  const ordered = useMemo(() => {
    const items = resumes.data ?? [];
    const rank = (kind: string) => (kind === "ORIGINAL" ? 0 : kind === "VARIANT" ? 1 : 2);
    return [...items].sort(
      (a, b) => rank(a.kind) - rank(b.kind) || a.label.localeCompare(b.label),
    );
  }, [resumes.data]);

  return (
    <>
      <PageHeader
        title="Resumes"
        description="Your original CV and every version made from it."
      />
      <ReadinessNotice />
      {resumes.isPending ? <LoadingState label="Loading your resumes" /> : null}
      {resumes.error ? <ErrorState error={resumes.error} /> : null}
      {notice !== null ? (
        <div
          role="status"
          className="mb-4 rounded-lg border border-border-subtle p-4 text-sm"
        >
          {notice}
        </div>
      ) : null}

      {resumes.data && ordered.length === 0 ? (
        <EmptyState
          title="No resumes"
          description="Upload your CV to get started. Your original upload is never rewritten."
        />
      ) : null}

      <ul className="space-y-4">
        {ordered.map((resume) => (
          <ResumeRow key={resume.id} resume={resume} onNotice={setNotice} />
        ))}
      </ul>
    </>
  );
}

function ResumeRow({
  resume,
  onNotice,
}: {
  resume: ResumeSummary;
  onNotice: (message: string | null) => void;
}) {
  const client = useQueryClient();
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const errorId = `version-label-${resume.id}-error`;
  const version = useMutation({
    mutationFn: () => api.createResumeVersion(resume.id, label.trim()),
    onSuccess: (created) => {
      setLabel("");
      setError(null);
      onNotice(`Created "${created.label}".`);
      void client.invalidateQueries({ queryKey: ["resumes"] });
    },
    onError: (cause) => {
      // A 422 that names the field brings its own message with it, and
      // that message belongs beside the input it is about: the client
      // check's own sentence is a fallback, not a replacement.
      const problem = cause instanceof ApiProblem ? cause : null;
      setError(
        problem?.fieldErrors["label"] ??
          problem?.message ??
          "The version could not be created.",
      );
    },
  });

  const view = async () => {
    onNotice(null);
    try {
      const pdf = await api.renderResumePdf(resume.id);
      // Opened, never logged and never read into the page: the
      // candidate reads the document, the agent does not.
      if (typeof URL.createObjectURL !== "function") {
        onNotice("This browser cannot open the rendered resume.");
        return;
      }
      const url = URL.createObjectURL(pdf);
      window.open(url, "_blank", "noopener,noreferrer");
      URL.revokeObjectURL(url);
    } catch (cause) {
      onNotice(
        cause instanceof ApiProblem
          ? `The resume could not be rendered: ${cause.message}`
          : "The resume could not be rendered.",
      );
    }
  };

  return (
    <li className="rounded-lg border border-border-subtle p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="font-medium">{resume.label}</p>
          <p className="text-xs text-secondary">
            {resume.filename} · {formatBytes(resume.size_bytes)}
            {resume.page_count !== null ? ` · ${resume.page_count} pages` : ""}
            {resume.is_scanned ? " · scanned, text not extractable" : ""}
          </p>
        </div>
        <StatusBadge status={resume.kind === "ORIGINAL" ? "info" : "neutral"}>
          {kindLabel(resume.kind)}
        </StatusBadge>
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => void view()}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          View rendered PDF
        </button>
      </div>

      {resume.kind === "ORIGINAL" ? (
        <p className="mt-2 text-xs text-secondary">
          Your original is immutable. Tailored versions reorder and emphasise facts
          already here; they never add a claim.
        </p>
      ) : (
        <form
          className="mt-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (label.trim().length === 0) {
              setError("Name the version so you can tell it apart later.");
              return;
            }
            setError(null);
            void version.mutate();
          }}
        >
          <div>
            <label
              htmlFor={`version-label-${resume.id}`}
              className="block text-xs font-medium"
            >
              New version name
            </label>
            <input
              id={`version-label-${resume.id}`}
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              aria-invalid={error !== null}
              // The message is reachable from the control it is about,
              // so a screen reader announces it while the input is
              // focused rather than leaving it as a paragraph the
              // candidate has to find.
              aria-describedby={error !== null ? errorId : undefined}
              className="mt-1 rounded-md border border-input bg-input px-2 py-1 text-sm"
            />
          </div>
          <button
            type="submit"
            disabled={version.isPending}
            className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
          >
            Create version
          </button>
        </form>
      )}
      {error !== null ? (
        <p id={errorId} role="alert" className="mt-2 text-sm text-status-danger">
          {error}
        </p>
      ) : null}
    </li>
  );
}

/** "1024" -> "1 KB". A stored size the API never reported stays 0. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "unknown size";
  if (bytes < 1024) return `${bytes} B`;
  return `${Math.round(bytes / 1024)} KB`;
}
