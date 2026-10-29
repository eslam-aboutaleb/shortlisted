import { useState } from "react";
import { api, type ResumeSummary, type ConnectionTestResult } from "@/lib/api";
import { Button } from "@/components/ui/button";

export function SelectedCvProbe({
  disabled,
  onComplete,
}: {
  disabled: boolean;
  onComplete: () => Promise<void>;
}) {
  const [resumes, setResumes] = useState<ResumeSummary[] | null>(null);
  const [resumeId, setResumeId] = useState("");
  const [fields, setFields] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ConnectionTestResult | null>(null);
  async function open() {
    setBusy(true);
    setError(null);
    try {
      setResumes((await api.listResumes()).filter((cv) => cv.kind === "original"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Your CVs could not be loaded.");
    } finally {
      setBusy(false);
    }
  }
  async function run() {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(
        await api.testSelectedCv(
          resumeId,
          fields
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      );
      await onComplete();
    } catch (err) {
      setError(err instanceof Error ? err.message : "The selected CV test failed.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-2 border-t border-border pt-3 text-sm">
      <Button variant="outline" size="sm" disabled={disabled || busy} onClick={open}>
        Test selected CV
      </Button>
      {resumes !== null && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">
            Reparse one of your saved CVs and check text you know it contains. This reads
            your stored file locally and does not send it to an AI provider. A passing
            result applies to this document; it grants no employer-site permissions.
          </p>
          {resumes.length === 0 ? (
            <p>Upload an original CV first.</p>
          ) : (
            <>
              <label className="block" htmlFor="probe-cv">
                CV to test
              </label>
              <select
                id="probe-cv"
                className="w-full rounded border bg-background p-2"
                value={resumeId}
                disabled={disabled || busy}
                onChange={(event) => {
                  setResumeId(event.target.value);
                  setResult(null);
                }}
              >
                <option value="">Select your CV</option>
                {resumes.map((cv) => (
                  <option key={cv.id} value={cv.id}>
                    {cv.label || cv.filename}
                  </option>
                ))}
              </select>
              <label className="block" htmlFor="probe-fields">
                Fields to corroborate, one per line (up to 8)
              </label>
              <textarea
                id="probe-fields"
                className="w-full rounded border bg-background p-2"
                rows={3}
                maxLength={1608}
                value={fields}
                disabled={disabled || busy}
                onChange={(event) => {
                  setFields(event.target.value);
                  setResult(null);
                }}
              />
              <Button
                size="sm"
                disabled={disabled || busy || !resumeId || !fields.trim()}
                onClick={run}
              >
                {busy ? "Checking CV…" : "Run CV test"}
              </Button>
            </>
          )}
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {result && (
        <div role="status" className="space-y-1 text-xs">
          <p>{result.message}</p>
          <p>Functional test · Selected document only · {result.provider}</p>
          {result.observed_at && (
            <p>Observed {new Date(result.observed_at).toLocaleString()}</p>
          )}
        </div>
      )}
    </div>
  );
}
