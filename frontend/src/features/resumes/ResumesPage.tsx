/**
 * Resumes (spec §26, §27).
 *
 * The original CV and the tailored versions generated per
 * application. The distinction the page has to keep sharp is
 * kind: an ORIGINAL is what the candidate uploaded, a VARIANT is a
 * real document the candidate can read, and a TAILORED version was
 * produced for one application.
 *
 * What the agent will not do is a different question from what the
 * candidate may do. The agent never rewrites an upload - a tailored
 * version reorders and emphasises facts already there and never adds
 * a claim - so that half of the truth is stated rather than edited
 * into. The stored file, though, is the candidate's own: they can
 * replace it or delete it from here. A resume that generated
 * versions has to have those deleted first, which is the backend's
 * refusal to state in its own words rather than this page's guess.
 */

import { useMemo, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { PageHeader } from "@/components/layout/AppShell";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { ApiProblem, api, type ResumeSummary } from "@/lib/api";

import { ResumeHistoryDialog } from "./ResumeHistoryDialog";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";

const RESOURCE_STALE_MS = 30_000;

const KIND_LABELS: Record<string, string> = {
  ORIGINAL: "Your original upload",
  VARIANT: "Variant",
  TAILORED: "Tailored for one application",
  original: "Your original upload",
  variant: "Variant",
  tailored: "Tailored for one application",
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

/**
 * The backend's own sentence for a refusal.
 *
 * `ApiProblem` is built from the problem body, so its message *is*
 * the `detail` the backend wrote: a 409 that says the derived
 * versions have to be deleted first is advice the candidate can act
 * on, and replacing it with "something went wrong" would throw that
 * away.
 */
function refusal(cause: unknown): string | null {
  if (cause instanceof ApiProblem) return cause.message;
  if (cause instanceof Error && cause.message) return cause.message;
  return null;
}

export function ResumesPage() {
  const resumes = useResumes();
  const [notice, setNotice] = useState<string | null>(null);

  const ordered = useMemo(() => {
    const items = resumes.data ?? [];
    const rank = (kind: string) => {
      const normalized = kind.toLowerCase();
      return normalized === "original" ? 0 : normalized === "variant" ? 1 : 2;
    };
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

  // The two dialogs a row can open. Each is closed on the way out so a
  // reopen never shows the previous attempt's file or its refusal.
  const [replaceOpen, setReplaceOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [replaceError, setReplaceError] = useState<string | null>(null);
  const [progress, setProgress] = useState<number | null>(null);

  const [historyOpen, setHistoryOpen] = useState(false);

  const fileInputId = `replace-file-${resume.id}`;
  const fileHintId = `replace-file-${resume.id}-hint`;
  const replaceErrorId = `replace-file-${resume.id}-error`;
  const unavailableId = `management-unavailable-${resume.id}`;

  const tailored = resume.kind.toUpperCase() === "TAILORED";
  const original = resume.kind.toUpperCase() === "ORIGINAL";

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

  const replace = useMutation({
    mutationFn: (chosen: File) => api.replaceResume(resume.id, chosen, setProgress),
    onSuccess: (updated, chosen) => {
      setReplaceOpen(false);
      setFile(null);
      setReplaceError(null);
      setProgress(null);
      // The stored name, which is the one the next read of the list
      // shows: announcing the name the candidate picked would be a
      // guess if the backend normalised it.
      const notes = (updated.warnings ?? []).filter((warning) => warning.length > 0);
      const stored = updated.already_stored ? " Those bytes were already stored." : "";
      onNotice(
        [`Replaced "${updated.filename ?? chosen.name}".`, ...notes, stored]
          .filter((part) => part.length > 0)
          .join(" "),
      );
      void client.invalidateQueries({ queryKey: ["resumes"] });
    },
    onError: (cause) => {
      // Both refusals are the candidate's next action, so both go
      // where the candidate is looking: the page notice, and the
      // message the file input describes. A 409 says the derived
      // versions have to go first; a 422 or 413 says something about
      // the file itself.
      setProgress(null);
      const message = refusal(cause) ?? "The file could not be replaced.";
      setReplaceError(message);
      onNotice(`The file was not replaced: ${message}`);
    },
  });

  const remove = useMutation({
    mutationFn: () => api.deleteResume(resume.id),
    onSuccess: () => {
      setDeleteOpen(false);
      onNotice(`Deleted "${resume.label}".`);
      void client.invalidateQueries({ queryKey: ["resumes"] });
    },
    onError: (cause) => {
      // A resume with derived versions is refused, and the refusal is
      // the whole answer: the candidate has to delete those first.
      const message = refusal(cause) ?? "The resume could not be deleted.";
      onNotice(`The resume was not deleted: ${message}`);
    },
  });

  const view = async () => {
    onNotice(null);
    try {
      const pdf =
        resume.kind.toLowerCase() === "tailored"
          ? await api.getResumeFile(resume.id)
          : await api.renderResumePdf(resume.id);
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

  /**
   * The stored document, as the candidate uploaded it.
   *
   * The rendered PDF is what the agent produced; this is the file the
   * candidate's own browser sent, and it is the only one that shows
   * what is actually stored. It is handed straight to an object URL:
   * opened, never read, never logged.
   *
   * The URL is revoked once the tab that opened it has loaded, not the
   * instant `window.open` returns. The tab fetches the blob in a later
   * task, so revoking at once can land before that fetch and the preview
   * the candidate asked for comes back blank. A blocked popup is a
   * "null" window rather than an exception, so saying so is the only way
   * the candidate learns why nothing opened.
   */
  const openStoredFile = async () => {
    onNotice(null);
    try {
      const blob = await api.getResumeFile(resume.id);
      if (typeof URL.createObjectURL !== "function") {
        onNotice("This browser cannot open the stored file.");
        return;
      }
      const url = URL.createObjectURL(blob);
      const opened = window.open(url, "_blank", "noopener,noreferrer");
      if (opened === null) {
        URL.revokeObjectURL(url);
        onNotice("Your browser blocked the preview window for this file.");
        return;
      }
      opened.addEventListener(
        "load",
        () => {
          URL.revokeObjectURL(url);
        },
        { once: true },
      );
    } catch (cause) {
      onNotice(
        cause instanceof ApiProblem
          ? `The stored file could not be opened: ${cause.message}`
          : "The stored file could not be opened.",
      );
    }
  };

  const submitReplace = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (file === null) {
      // Chosen here rather than sent: an empty upload is a round-trip
      // the backend would refuse with a 422, and the message beside
      // the control answers the question the candidate actually has.
      setReplaceError("Choose the file to store in its place.");
      return;
    }
    setReplaceError(null);
    setProgress(null);
    void replace.mutate(file);
  };

  const closeReplace = () => {
    setReplaceOpen(false);
    setFile(null);
    setReplaceError(null);
    setProgress(null);
  };

  return (
    <li className="rounded-lg border border-border-subtle p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <button
            type="button"
            className="block text-left font-medium hover:underline"
            aria-haspopup="dialog"
            aria-label={`View version history for ${resume.label}`}
            onClick={() => setHistoryOpen(true)}
          >
            {resume.label}
          </button>
          <p className="text-xs text-secondary">
            {resume.filename} · {formatBytes(resume.size_bytes)}
            {resume.page_count !== null ? ` · ${resume.page_count} pages` : ""}
            {resume.is_scanned ? " · scanned, text not extractable" : ""}
          </p>
        </div>
        <StatusBadge status={original ? "info" : "neutral"}>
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
        <button
          type="button"
          onClick={() => void openStoredFile()}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          View uploaded file
        </button>
        <button
          type="button"
          onClick={() => setReplaceOpen(true)}
          disabled={tailored}
          // A tailored resume is generated from the original, so there
          // is no upload of the candidate's to replace. The button
          // states that it is unavailable and the sentence beside it
          // says why, rather than the row quietly lacking a control.
          aria-describedby={tailored ? unavailableId : undefined}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          Replace file
        </button>
        <button
          type="button"
          onClick={() => setDeleteOpen(true)}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Delete
        </button>
      </div>

      {tailored ? (
        <p id={unavailableId} className="mt-2 text-xs text-secondary">
          A tailored resume is generated from your original for one application, so it has
          no upload of yours to replace. You can still delete it.
        </p>
      ) : null}

      {original ? (
        <p className="mt-2 text-xs text-secondary">
          Your original is immutable to the agent: tailored versions reorder and emphasise
          facts already here, and they never add a claim. Replacing or deleting this file
          is your own action.
        </p>
      ) : null}
      {original ? (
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
      ) : null}
      {error !== null ? (
        <p id={errorId} role="alert" className="mt-2 text-sm text-status-danger">
          {error}
        </p>
      ) : null}

      <ResumeHistoryDialog
        resumeId={resume.id}
        label={resume.label}
        open={historyOpen}
        onOpenChange={setHistoryOpen}
      />
      <Dialog
        open={replaceOpen}
        // The file and the refusal are cleared on the way out, so a
        // reopen never shows the previous attempt's choice.
        onOpenChange={(open) => (open ? setReplaceOpen(true) : closeReplace())}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Replace the stored file</DialogTitle>
            <DialogDescription>
              {`The file you choose replaces the document stored behind “${resume.label}”. A resume with versions made from it has to have those deleted first.`}
            </DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={submitReplace}>
            <div>
              <label htmlFor={fileInputId} className="block text-xs font-medium">
                New file
              </label>
              <input
                id={fileInputId}
                type="file"
                accept=".pdf,.doc,.docx"
                onChange={(event) => {
                  setFile(event.target.files?.[0] ?? null);
                  setReplaceError(null);
                }}
                aria-invalid={replaceError !== null}
                // The refusal is reachable from the control it is
                // about: a screen reader announces it while the input
                // is focused, and the hint describes the file while
                // there is nothing to refuse.
                aria-describedby={replaceError !== null ? replaceErrorId : fileHintId}
                className="mt-1 block w-full rounded-md border border-input bg-input px-2 py-1 text-sm"
              />
              <p id={fileHintId} className="mt-1 text-xs text-muted-safe">
                PDF, DOC or DOCX, up to the upload size limit.
              </p>
            </div>
            {replace.isPending ? (
              <p role="status" className="text-sm text-secondary">
                {progress === null ? "Uploading…" : `Uploading… ${progress}%`}
              </p>
            ) : null}
            {replaceError !== null ? (
              <p id={replaceErrorId} role="alert" className="text-sm text-status-danger">
                {replaceError}
              </p>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={closeReplace}>
                Cancel
              </Button>
              <Button type="submit" disabled={replace.isPending}>
                Replace file
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={`Delete “${resume.label}”?`}
        description={`This deletes the resume and the file stored behind it. Any version made from it has to be deleted first. This cannot be undone.`}
        confirmLabel="Delete resume"
        cancelLabel="Keep resume"
        variant="destructive"
        onConfirm={() => {
          void remove.mutate();
        }}
      />
    </li>
  );
}

/** "1024" -> "1 KB". A stored size the API never reported stays 0. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "unknown size";
  if (bytes < 1024) return `${bytes} B`;
  return `${Math.round(bytes / 1024)} KB`;
}
