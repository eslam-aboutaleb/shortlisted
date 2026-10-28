import { useState } from "react";
import { AlertTriangle, Check, ExternalLink, RefreshCw } from "@/components/ui/icons";
import type { InterventionData } from "./types";

interface InterventionCardProps {
  intervention: InterventionData;
  onResolveAnswer?: (
    interventionId: string,
    answer: string,
    saveToBank: boolean,
  ) => Promise<void>;
  onTriggerTakeover?: (applicationId: string) => void;
  onRetryUpload?: (interventionId: string) => Promise<void>;
  onSkip?: (interventionId: string) => void;
  isMobile?: boolean;
}

export function InterventionCard({
  intervention,
  onResolveAnswer,
  onTriggerTakeover,
  onRetryUpload,
  onSkip,
  isMobile = false,
}: InterventionCardProps) {
  const [answerInput, setAnswerInput] = useState("");
  const [saveToBank, setSaveToBank] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleAnswerSubmit = async () => {
    if (!answerInput.trim() || isSubmitting) return;
    setIsSubmitting(true);
    try {
      await onResolveAnswer?.(intervention.id, answerInput.trim(), saveToBank);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section
      role="alert"
      aria-label={`Action required for ${intervention.job_title}`}
      className="my-3 rounded-xl border border-status-action/50 bg-status-action-surface p-4 shadow-sm text-xs"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <span className="flex size-7 items-center justify-center rounded-lg bg-status-action/20 text-status-action shrink-0 mt-0.5">
            <AlertTriangle className="size-4" />
          </span>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-primary">Intervention Needed</span>
              <span className="rounded bg-canvas border border-border px-1.5 py-0.5 text-[10px] font-mono uppercase text-secondary">
                {intervention.kind.replace(/_/g, " ")}
              </span>
            </div>
            <h3 className="font-bold text-primary mt-0.5 text-sm">
              {intervention.job_title} @ {intervention.company}
            </h3>
            <p className="text-secondary mt-1 leading-relaxed">
              {intervention.description}
            </p>
          </div>
        </div>

        {onSkip && !intervention.resolved ? (
          <button
            type="button"
            onClick={() => onSkip(intervention.id)}
            className="rounded border border-border bg-canvas px-2.5 py-1 text-xs text-muted-safe hover:text-primary transition"
          >
            Skip
          </button>
        ) : null}
      </div>

      {intervention.resolved ? (
        <div className="mt-3 flex items-center gap-1.5 text-status-success font-semibold">
          <Check className="size-4" /> Response recorded. Check the application status.
        </div>
      ) : (
        <div className="mt-3 pt-3 border-t border-border-subtle">
          {/* Missing Answer Input */}
          {intervention.kind === "missing_answer" ? (
            <div className="space-y-2">
              <label className="block font-medium text-primary">
                {intervention.question_text ||
                  "Please provide the requested information:"}
              </label>

              {intervention.options && intervention.options.length > 0 ? (
                <div className="flex flex-wrap gap-2 my-1">
                  {intervention.options.map((opt) => (
                    <button
                      key={opt}
                      type="button"
                      onClick={() => setAnswerInput(opt)}
                      className={[
                        "rounded-md border px-2.5 py-1 text-xs transition",
                        answerInput === opt
                          ? "border-accent bg-accent-subtle font-semibold text-primary"
                          : "border-border bg-canvas text-secondary hover:bg-surface-sunken",
                      ].join(" ")}
                    >
                      {opt}
                    </button>
                  ))}
                </div>
              ) : (
                <input
                  type="text"
                  value={answerInput}
                  onChange={(e) => setAnswerInput(e.target.value)}
                  placeholder="Type answer here..."
                  className="w-full rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-primary outline-none focus:border-accent"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void handleAnswerSubmit();
                    }
                  }}
                />
              )}

              <label className="flex items-center gap-2 cursor-pointer pt-1 text-secondary">
                <input
                  type="checkbox"
                  checked={saveToBank}
                  onChange={(e) => setSaveToBank(e.target.checked)}
                  className="rounded accent-accent"
                />
                Save to Answer Bank for future applications
              </label>

              <div className="flex justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => void handleAnswerSubmit()}
                  disabled={!answerInput.trim() || isSubmitting}
                  className="rounded-lg bg-accent px-4 py-1.5 font-semibold text-white shadow-xs hover:brightness-95 disabled:opacity-50"
                >
                  {isSubmitting ? "Submitting..." : "Continue Application"}
                </button>
              </div>
            </div>
          ) : null}

          {/* CAPTCHA / MFA / Login Browser Takeover */}
          {intervention.kind === "captcha_mfa_login" ? (
            <div className="space-y-2">
              {isMobile ? (
                <p className="rounded-md bg-canvas border border-border-subtle p-2 text-secondary">
                  Remote browser takeover is not supported on mobile devices. Your draft
                  is safely preserved; please log in or complete the verification on
                  desktop.
                </p>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-secondary">
                    Verification required in employer portal. Take over control in secure
                    browser preview.
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      if (intervention.application_id && onTriggerTakeover) {
                        onTriggerTakeover(intervention.application_id);
                      }
                    }}
                    className="flex items-center gap-1.5 rounded-lg bg-status-action text-white px-3.5 py-1.5 font-semibold hover:brightness-95"
                  >
                    Open Browser Takeover <ExternalLink className="size-3.5" />
                  </button>
                </div>
              )}
            </div>
          ) : null}

          {/* Upload Failure */}
          {intervention.kind === "upload_failure" ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-secondary">
                CV upload failed on employer ATS. Click retry or check document format.
              </p>
              <button
                type="button"
                onClick={() => void onRetryUpload?.(intervention.id)}
                className="flex items-center gap-1.5 rounded-lg bg-accent text-white px-3 py-1.5 font-semibold hover:brightness-95"
              >
                <RefreshCw className="size-3.5" /> Retry Upload
              </button>
            </div>
          ) : null}

          {/* Provider Authorization Rejection */}
          {intervention.kind === "provider_rejection" ? (
            <div className="space-y-1.5">
              <p className="text-secondary">
                No application was sent. The email or platform rejected authorization for
                this domain.
              </p>
              <span className="text-[11px] text-muted-safe block">
                Verify provider connection settings or authorize in Connections center.
              </span>
            </div>
          ) : null}

          {/* Unsupported Site */}
          {intervention.kind === "unsupported_site" ? (
            <div className="space-y-1">
              <p className="text-secondary">
                This site requires custom manual submission. Your application draft and
                answers are preserved.
              </p>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}
