/**
 * Wizard step 1 — CV upload.
 *
 * Flow: drag/drop or browse -> upload with progress -> parse
 * status polling -> extraction review. The review is editable
 * per section; profile edits update the draft immediately (so a
 * reload keeps them) and are pushed to the profile API, which now
 * writes them for the candidate. Where a write is refused, the
 * section says plainly that nothing reached the server and where
 * the edit did or did not survive, so a refusal can never read as
 * a success.
 */

import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiProblem } from "@/lib/api";

import { onboardingApi } from "../api";
import { TextAreaField, TextField } from "../components/Field";
import type { CandidateProfile, CareerFact, OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

const ACCEPTED_EXTENSIONS = [".pdf", ".doc", ".docx"];

const POLL_INTERVAL_MS = 500;
/**
 * How long the wizard waits for the profile before saying so.
 *
 * The extraction is one model call over the whole CV, plus the
 * knowledge-base rebuild that follows it, and it takes about a minute
 * and a half for a full-page CV - measured, not guessed. The ceiling is
 * deliberately generous rather than tight: a wizard that gives up on an
 * extraction which then succeeds on the Profile page has told the
 * candidate something false.
 */
const PARSE_TIMEOUT_MS = 240_000;

type UploadStatus =
  | "idle"
  | "checking"
  | "uploading"
  | "parsing"
  | "host-required"
  | "parse-failed"
  | "extracted"
  | "error";

interface StepCvUploadProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
  /** Test seams for the parse-polling loop. */
  readonly pollIntervalMs?: number;
  readonly parseTimeoutMs?: number;
}

export function StepCvUpload({
  draft,
  errors,
  onUpdate,
  pollIntervalMs = POLL_INTERVAL_MS,
  parseTimeoutMs = PARSE_TIMEOUT_MS,
}: StepCvUploadProps) {
  const queryClient = useQueryClient();
  const savedResumes = useQuery({
    queryKey: ["resumes"],
    queryFn: () => onboardingApi.listResumes(),
    staleTime: 30_000,
  });
  const [status, setStatus] = useState<UploadStatus>(() =>
    draft.resumeId
      ? draft.profile?.original_resume_id === draft.resumeId
        ? "extracted"
        : "parsing"
      : "idle",
  );
  const [resumeIdBeingParsed, setResumeIdBeingParsed] = useState(draft.resumeId);
  const [progress, setProgress] = useState(0);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [fileName, setFileName] = useState<string | null>(draft.resumeFilename);
  const selectableResumes = (savedResumes.data ?? []).filter(
    (resume) => resume.kind.toLowerCase() === "original" && !resume.is_scanned,
  );

  const handleFile = useCallback(
    async (file: File) => {
      const extension = `.${file.name.split(".").pop()?.toLowerCase()}`;
      if (!ACCEPTED_EXTENSIONS.includes(extension)) {
        setStatus("error");
        setUploadError(
          "Only PDF, DOC and DOCX files are supported. The API also checks the file contents, not just the extension.",
        );
        return;
      }
      setStatus("uploading");
      setUploadError(null);
      setProgress(0);
      setFileName(file.name);
      try {
        const upload = await onboardingApi.uploadResume(file, setProgress);
        setResumeIdBeingParsed(upload.id);
        onUpdate({ resumeId: upload.id, resumeFilename: file.name, profile: null });
        void queryClient.invalidateQueries({ queryKey: ["resumes"] });
        setStatus(upload.parsing_mode === "host" ? "host-required" : "parsing");
      } catch (error) {
        setStatus("error");
        setUploadError(describeError(error));
      }
    },
    [onUpdate, queryClient],
  );

  const selectSavedResume = useCallback(
    (event: React.ChangeEvent<HTMLSelectElement>) => {
      const resumeId = event.target.value;
      if (!resumeId) {
        setResumeIdBeingParsed(null);
        setFileName(null);
        setUploadError(null);
        onUpdate({ resumeId: null, resumeFilename: null, profile: null });
        setStatus("idle");
        return;
      }
      const selected = selectableResumes.find((resume) => resume.id === resumeId);
      if (!selected) return;

      setFileName(selected.filename);
      setUploadError(null);
      setResumeIdBeingParsed(selected.id);
      onUpdate({
        resumeId: selected.id,
        resumeFilename: selected.filename,
        profile: null,
      });
      setStatus("checking");

      void (async () => {
        try {
          let profile: CandidateProfile | null = null;
          try {
            profile = await onboardingApi.getProfile();
          } catch (error) {
            if (!(error instanceof ApiProblem && error.code === "profile")) {
              throw error;
            }
          }

          if (profile?.original_resume_id === selected.id) {
            onUpdate({ profile });
            setStatus("extracted");
            void queryClient.invalidateQueries({ queryKey: ["career-facts"] });
            return;
          }

          const result = await onboardingApi.extractProfileFromResume(selected.id);
          setStatus(result.parsing_mode === "host" ? "host-required" : "parsing");
        } catch (error) {
          setStatus("error");
          setUploadError(describeError(error));
        }
      })();
    },
    [onUpdate, queryClient, selectableResumes],
  );

  // Parse-status polling: the extraction runs server-side, so the
  // profile 404s until it is ready. A run that already failed says so
  // on the resume row, and the poll stops there rather than waiting
  // out the timeout on a failure the server already knows about.
  // Polling stops on success, failure, timeout or unmount.
  useEffect(() => {
    if (status !== "parsing" && status !== "host-required") return;
    let cancelled = false;
    const startedAt = Date.now();
    const checkExtractionFailure = async (): Promise<boolean> => {
      if (!resumeIdBeingParsed) return false;
      try {
        const resumes = await onboardingApi.listResumes();
        const resume = resumes.find((item) => item.id === resumeIdBeingParsed);
        if (resume?.extraction_error && !cancelled) {
          setParseError(resume.extraction_error);
          setStatus("parse-failed");
          return true;
        }
      } catch {
        // The failure check is a courtesy on top of the profile poll:
        // a resumes-list outage must not end an extraction that may
        // still be running.
      }
      return false;
    };
    const poll = async () => {
      try {
        const profile = await onboardingApi.getProfile();
        if (resumeIdBeingParsed && profile.original_resume_id !== resumeIdBeingParsed) {
          if (await checkExtractionFailure()) return;
          if (
            !cancelled &&
            status === "parsing" &&
            Date.now() - startedAt > parseTimeoutMs
          ) {
            setStatus("error");
            setUploadError(
              "Reading your CV is taking longer than expected. Extraction may still finish in the background. Check Profile, or choose the CV again to retry.",
            );
          }
          return;
        }
        if (!cancelled) {
          onUpdate({ profile });
          setStatus("extracted");
          void queryClient.invalidateQueries({ queryKey: ["career-facts"] });
        }
      } catch {
        if (await checkExtractionFailure()) return;
        if (
          !cancelled &&
          status === "parsing" &&
          Date.now() - startedAt > parseTimeoutMs
        ) {
          setStatus("error");
          setUploadError(
            "Reading your CV is taking longer than expected. Extraction may still finish in the background. Check Profile, or choose the CV again to retry.",
          );
        }
      }
    };
    void poll();
    const timer = setInterval(() => void poll(), pollIntervalMs);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [
    status,
    resumeIdBeingParsed,
    pollIntervalMs,
    parseTimeoutMs,
    onUpdate,
    queryClient,
  ]);

  const retryParsing = useCallback(async () => {
    if (!resumeIdBeingParsed) return;
    setRetrying(true);
    try {
      const result = await onboardingApi.extractProfileFromResume(resumeIdBeingParsed);
      setParseError(null);
      void queryClient.invalidateQueries({ queryKey: ["resumes"] });
      setStatus(result.parsing_mode === "host" ? "host-required" : "parsing");
    } catch (error) {
      setParseError(describeError(error));
    } finally {
      setRetrying(false);
    }
  }, [resumeIdBeingParsed, queryClient]);

  const onDrop = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      const file = event.dataTransfer.files?.[0];
      if (file) void handleFile(file);
    },
    [handleFile],
  );

  const onBrowse = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const file = event.target.files?.[0];
      if (file) void handleFile(file);
      event.target.value = "";
    },
    [handleFile],
  );

  return (
    <section aria-labelledby="step-cv-heading">
      <h2 id="step-cv-heading" className="mb-1 text-lg font-semibold">
        Upload your CV
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Your CV is parsed locally by the agent: the file is stored encrypted, and the
        extracted profile is shown here for review before you continue.
      </p>

      <div className="mb-4 rounded-lg border border-border-subtle p-4">
        <label htmlFor="saved-cv" className="mb-2 block text-sm font-medium text-primary">
          Choose an uploaded CV
        </label>
        <select
          id="saved-cv"
          value={draft.resumeId ?? ""}
          onChange={selectSavedResume}
          aria-invalid={errors.resume ? true : undefined}
          aria-describedby={errors.resume ? "resume-error" : undefined}
          disabled={
            savedResumes.isPending ||
            status === "checking" ||
            status === "uploading" ||
            status === "parsing"
          }
          className="w-full rounded-md border border-border bg-input-background px-3 py-2 text-sm"
        >
          <option value="">Select a saved CV</option>
          {selectableResumes.map((resume) => (
            <option key={resume.id} value={resume.id}>
              {resume.label || resume.filename}
            </option>
          ))}
        </select>
        {savedResumes.isPending ? (
          <p role="status" className="mt-2 text-xs text-secondary">
            Loading your saved CVs…
          </p>
        ) : null}
        {savedResumes.error ? (
          <p role="alert" className="mt-2 text-xs text-status-danger-label">
            Saved CVs could not be loaded. You can still upload one below.
          </p>
        ) : null}
        {savedResumes.data && selectableResumes.length === 0 ? (
          <p className="mt-2 text-xs text-secondary">
            No readable original CVs are saved yet. Upload a CV below or add one on the
            Resumes page.
          </p>
        ) : null}
      </div>

      {status === "idle" || status === "error" ? (
        <DropZone
          onDrop={onDrop}
          onBrowse={onBrowse}
          error={status === "error" ? (uploadError ?? undefined) : undefined}
        />
      ) : null}

      {status === "uploading" ? (
        <div role="status" aria-live="polite" className="mb-4">
          <progress max={100} value={progress} className="w-full">
            {progress}%
          </progress>
          <p className="mt-1 text-sm text-secondary">
            Uploading {fileName}… {progress}%
          </p>
        </div>
      ) : null}

      {status === "checking" ? (
        <p role="status" aria-live="polite" className="mb-4 text-sm text-secondary">
          Checking the selected CV and preparing its profile…
        </p>
      ) : null}

      {status === "host-required" ? (
        <div role="status" aria-live="polite" className="mb-4 text-sm text-secondary">
          Your CV text is ready. Ask your connected assistant to finish parsing your CV.
          This page will update when the profile is saved.
        </div>
      ) : null}

      {status === "parsing" ? (
        <div role="status" aria-live="polite" className="mb-4">
          <p className="text-sm text-secondary">
            Parsing your CV and extracting your profile…
          </p>
        </div>
      ) : null}

      {status === "parse-failed" ? (
        <div role="alert" className="mb-4 rounded-lg border border-status-danger p-4">
          <p className="text-sm font-medium text-status-danger-label">
            Profile extraction failed
          </p>
          <p className="mt-1 text-sm text-secondary" data-testid="parse-failure-detail">
            {parseError ?? "The server did not record why."}
          </p>
          <div className="mt-3 flex items-center gap-3">
            <button
              type="button"
              onClick={() => void retryParsing()}
              disabled={retrying}
              className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-60"
            >
              {retrying ? "Retrying…" : "Retry extraction"}
            </button>
            <button
              type="button"
              onClick={() => {
                setParseError(null);
                setUploadError(null);
                setResumeIdBeingParsed(null);
                setFileName(null);
                onUpdate({ resumeId: null, resumeFilename: null, profile: null });
                setStatus("idle");
              }}
              className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-surface-sunken"
            >
              Choose a different CV
            </button>
          </div>
        </div>
      ) : null}

      {status === "extracted" && draft.profile ? (
        <ExtractionReview profile={draft.profile} onUpdate={onUpdate} />
      ) : null}

      {errors.resume ? (
        <p
          id="resume-error"
          role="alert"
          className="mt-4 text-sm text-status-danger-label"
        >
          {errors.resume}
        </p>
      ) : null}
    </section>
  );
}

function describeError(error: unknown): string {
  if (error instanceof ApiProblem) {
    if (error.isBlocked) {
      return `The upload was refused by policy (${error.rule ?? "unknown rule"}).`;
    }
    return error.message;
  }
  if (error instanceof Error) return error.message;
  return "The upload failed.";
}

interface DropZoneProps {
  readonly onDrop: (event: React.DragEvent<HTMLDivElement>) => void;
  readonly onBrowse: (event: React.ChangeEvent<HTMLInputElement>) => void;
  readonly error?: string;
}

function DropZone({ onDrop, onBrowse, error }: DropZoneProps) {
  const [dragging, setDragging] = useState(false);
  return (
    <div className="mb-4">
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        data-testid="cv-drop-zone"
        className={[
          "rounded-lg border-2 border-dashed p-8 text-center",
          dragging ? "border-accent bg-accent-subtle" : "border-border",
        ].join(" ")}
      >
        <p className="text-sm text-secondary">Drag your CV here, or</p>
        <label
          htmlFor="cv-file"
          className="mt-2 inline-block cursor-pointer rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
        >
          Browse files
        </label>
        <input
          id="cv-file"
          type="file"
          accept=".pdf,.doc,.docx"
          onChange={onBrowse}
          aria-describedby={error ? "cv-file-error" : "cv-file-hint"}
          className="sr-only"
        />
        <p id="cv-file-hint" className="mt-2 text-xs text-muted-safe">
          PDF, DOC or DOCX, up to the upload size limit.
        </p>
      </div>
      {error ? (
        <p
          id="cv-file-error"
          role="alert"
          className="mt-2 text-sm text-status-danger-label"
        >
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** The sections of the extracted profile, editable per section. */
function ExtractionReview({
  profile,
  onUpdate,
}: {
  readonly profile: CandidateProfile;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}) {
  return (
    <div data-testid="extraction-review">
      <h3 className="mb-2 text-base font-semibold">Review your extracted profile</h3>
      <p className="mb-4 text-sm text-secondary">
        Extracted{" "}
        {profile.extracted_at ? new Date(profile.extracted_at).toLocaleString() : ""}.
        Correct anything the parser got wrong — edits are saved to the draft and pushed to
        the profile API.
      </p>

      <EditableProfileSection
        title="Contact"
        fields={[
          { key: "full_name", label: "Full name" },
          { key: "email", label: "Email" },
          { key: "phone", label: "Phone" },
        ]}
        profile={profile}
        onUpdate={onUpdate}
      />

      <EditableProfileSection
        title="Location"
        fields={[
          { key: "location_city", label: "City" },
          { key: "location_country", label: "Country" },
        ]}
        profile={profile}
        onUpdate={onUpdate}
      />

      <EditableProfileSection
        title="Professional"
        fields={[{ key: "headline", label: "Headline" }]}
        profile={profile}
        onUpdate={onUpdate}
      />

      <EditableProfileSection
        title="Summary"
        fields={[{ key: "summary", label: "Summary", multiline: true }]}
        profile={profile}
        onUpdate={onUpdate}
      />

      <CareerFactsList />
    </div>
  );
}

interface ProfileField {
  readonly key: keyof CandidateProfile;
  readonly label: string;
  readonly multiline?: boolean;
}

type PersistStatus = "idle" | "saving" | "saved" | "saved-locally" | "error";

const PERSIST_LABELS: Record<PersistStatus, string> = {
  idle: "",
  saving: "Saving…",
  saved: "Saved to your profile",
  // A 501 keeps the edit in the draft, but the copy must not imply the
  // backend has it: the profile still holds the extracted value.
  "saved-locally":
    "Not saved to the server — this edit lives only in the draft on this device",
  error: "Could not save. The edit is kept in the draft.",
};

/**
 * The same states for a career fact, which the wizard draft does not hold.
 *
 * A fact is read from `/profile/facts` and only ever kept in the query
 * cache, so a refused write leaves nothing behind and the card goes back
 * to what the parser extracted. Claiming the correction survived
 * somewhere would be the very dishonesty this label exists to avoid, so
 * both refusals say plainly that nothing reached the server and what is
 * on screen now.
 */
const FACT_PERSIST_LABELS: Record<PersistStatus, string> = {
  idle: "",
  saving: "Saving…",
  saved: "Saved to your profile",
  "saved-locally": "Not saved to the server — the extracted value is unchanged",
  error: "Could not save. The extracted value is unchanged.",
};

function EditableProfileSection({
  title,
  fields,
  profile,
  onUpdate,
}: {
  readonly title: string;
  readonly fields: readonly ProfileField[];
  readonly profile: CandidateProfile;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [persistStatus, setPersistStatus] = useState<PersistStatus>("idle");

  const startEditing = () => {
    setValues(
      Object.fromEntries(
        fields.map((field) => [field.key, String(profile[field.key] ?? "")]),
      ),
    );
    setPersistStatus("idle");
    setEditing(true);
  };

  const save = async () => {
    const patch = Object.fromEntries(
      fields.map((field) => [field.key, String(values[field.key] ?? "")]),
    ) as Partial<CandidateProfile>;
    onUpdate({ profile: { ...profile, ...patch } });
    setPersistStatus("saving");
    try {
      await onboardingApi.updateProfile({ ...profile, ...patch });
      setPersistStatus("saved");
    } catch (error) {
      // A 501 means the write side has not landed, so nothing reached
      // the server: the edit is already in the draft and is labelled
      // as a draft-only edit rather than a saved one.
      setPersistStatus(
        error instanceof ApiProblem && error.isNotImplemented ? "saved-locally" : "error",
      );
    }
    setEditing(false);
  };

  return (
    <div className="mb-4 rounded-lg border border-border-subtle p-4">
      <div className="mb-2 flex items-center justify-between">
        <h4 className="text-sm font-semibold">{title}</h4>
        <div className="flex items-center gap-2">
          {!editing ? (
            <button
              type="button"
              onClick={startEditing}
              className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-sunken"
            >
              Edit
            </button>
          ) : null}
          {persistStatus !== "idle" ? (
            <span role="status" aria-live="polite" className="text-xs text-muted-safe">
              {PERSIST_LABELS[persistStatus]}
            </span>
          ) : null}
        </div>
      </div>

      {!editing ? (
        <dl className="text-sm">
          {fields.map((field) => (
            <div key={field.key} className="mb-1">
              <dt className="text-xs text-muted-safe">{field.label}</dt>
              <dd>{profile[field.key] || "—"}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          {fields.map((field) =>
            field.multiline ? (
              <TextAreaField
                key={field.key}
                id={`profile-${field.key}`}
                label={field.label}
                rows={4}
                value={values[field.key] ?? ""}
                onChange={(event) =>
                  setValues({ ...values, [field.key]: event.target.value })
                }
              />
            ) : (
              <TextField
                key={field.key}
                id={`profile-${field.key}`}
                label={field.label}
                value={values[field.key] ?? ""}
                onChange={(event) =>
                  setValues({ ...values, [field.key]: event.target.value })
                }
              />
            ),
          )}
          <div className="mt-2 flex items-center gap-3">
            <button
              type="submit"
              className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-surface-sunken"
            >
              Cancel
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

function CareerFactsList() {
  const { data: facts, isError } = useQuery({
    // One key for one resource: the rest of the app reads the same
    // `/profile/facts` response under `["career-facts"]`, so a second
    // key here was a second copy of the same facts that could not be
    // invalidated by anything that wrote to the first.
    queryKey: ["career-facts"],
    queryFn: () => onboardingApi.listFacts(),
    staleTime: 30_000,
    retry: false,
  });

  return (
    <div className="mb-4">
      <h4 className="mb-2 text-sm font-semibold">Career facts</h4>
      {isError ? (
        <p className="text-sm text-status-danger-label" role="alert">
          Career facts could not be loaded. Any facts already extracted are kept in the
          draft.
        </p>
      ) : !facts ? (
        <p className="text-sm text-secondary" role="status">
          Loading career facts…
        </p>
      ) : facts.length === 0 ? (
        <p className="text-sm text-secondary">No career facts were extracted.</p>
      ) : (
        <ul className="flex flex-col gap-3">
          {facts.map((fact) => (
            <CareerFactCard key={fact.id} fact={fact} />
          ))}
        </ul>
      )}
    </div>
  );
}

function CareerFactCard({ fact }: { readonly fact: CareerFact }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(fact.title);
  const [organization, setOrganization] = useState(fact.organization ?? "");
  const [description, setDescription] = useState(fact.description ?? "");
  const [persistStatus, setPersistStatus] = useState<PersistStatus>("idle");

  const save = async () => {
    setPersistStatus("saving");
    try {
      const updated = await onboardingApi.updateFact(fact.id, {
        title,
        organization,
        description,
      });
      // The list is query-cached; a successful edit updates
      // the cache so the card shows what was saved.
      queryClient.setQueryData<CareerFact[]>(["career-facts"], (current) =>
        (current ?? []).map((item) => (item.id === fact.id ? updated : item)),
      );
      setPersistStatus("saved");
    } catch (error) {
      // A 501 means nothing reached the server: the stored fact still
      // says what the parser extracted, so the label says so rather
      // than claiming the correction is recorded.
      setPersistStatus(
        error instanceof ApiProblem && error.isNotImplemented ? "saved-locally" : "error",
      );
    }
    setEditing(false);
  };

  return (
    <li className="rounded-lg border border-border-subtle p-4">
      <div className="flex items-center justify-between">
        <div>
          <p className="text-sm font-medium">
            {fact.title}
            {fact.organization ? ` — ${fact.organization}` : ""}
          </p>
          <p className="mt-1 text-xs text-muted-safe">
            {fact.category}
            {fact.started_on ? ` · from ${fact.started_on}` : ""}
            {fact.is_current ? " · current" : ""}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {!editing ? (
            <button
              type="button"
              onClick={() => {
                setTitle(fact.title);
                setOrganization(fact.organization ?? "");
                setDescription(fact.description ?? "");
                setPersistStatus("idle");
                setEditing(true);
              }}
              className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-sunken"
            >
              Edit
            </button>
          ) : null}
          {persistStatus !== "idle" ? (
            <span role="status" aria-live="polite" className="text-xs text-muted-safe">
              {FACT_PERSIST_LABELS[persistStatus]}
            </span>
          ) : null}
        </div>
      </div>
      {fact.description && !editing ? (
        <p className="mt-1 text-sm text-secondary">{fact.description}</p>
      ) : null}
      {editing ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <TextField
            id={`fact-title-${fact.id}`}
            label="Title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
          <TextField
            id={`fact-organization-${fact.id}`}
            label="Organization"
            value={organization}
            onChange={(event) => setOrganization(event.target.value)}
          />
          <TextAreaField
            id={`fact-description-${fact.id}`}
            label="Description"
            rows={3}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
          <div className="mt-2 flex items-center gap-3">
            <button
              type="submit"
              className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-surface-sunken"
            >
              Cancel
            </button>
          </div>
        </form>
      ) : null}
    </li>
  );
}
