import { Check, ExternalLink, FileText } from "@/components/ui/icons";

export function AnswerProvenanceCard({
  question,
  answer,
  provenance,
  evidenceSnippet,
  confidence,
}: {
  question: string;
  answer: string;
  provenance: "USER_AUTHORITATIVE" | "TOOL_EVIDENCE" | "DOCUMENT_EVIDENCE" | "INFERRED";
  evidenceSnippet?: string;
  confidence?: number;
}) {
  return (
    <div className="rounded-xl border border-border-subtle bg-canvas p-3.5 shadow-2xs my-2 text-xs">
      <div className="flex items-center justify-between gap-2 mb-1.5">
        <span className="font-semibold text-primary">{question}</span>
        <span
          className={[
            "rounded-md px-2 py-0.5 text-[11px] font-medium uppercase tracking-wider",
            provenance === "USER_AUTHORITATIVE"
              ? "bg-accent-subtle text-accent"
              : provenance === "DOCUMENT_EVIDENCE"
                ? "bg-status-success/10 text-status-success"
                : "bg-surface-sunken text-secondary",
          ].join(" ")}
        >
          {provenance.replace("_", " ")}
        </span>
      </div>
      <p className="font-mono text-primary bg-surface-sunken/60 rounded px-2.5 py-1.5 my-1">
        {answer}
      </p>
      {evidenceSnippet ? (
        <p className="text-secondary mt-1 text-[11px] italic">
          Evidence: “{evidenceSnippet}”
        </p>
      ) : null}
      {confidence !== undefined ? (
        <span className="text-[10px] text-muted-safe block mt-1">
          Confidence: {Math.round(confidence * 100)}%
        </span>
      ) : null}
    </div>
  );
}

export function CVTailoringEvidenceCard({
  jobTitle,
  company,
  atsScore,
  coveragePercent,
  rationale,
  resumeLabel,
  onOpenResume,
}: {
  jobTitle: string;
  company: string;
  atsScore: number;
  coveragePercent?: number;
  rationale: string;
  resumeLabel: string;
  onOpenResume?: () => void;
}) {
  return (
    <div className="rounded-xl border border-accent/30 bg-accent-subtle/30 p-3.5 shadow-2xs my-2 text-xs">
      <div className="flex items-center justify-between gap-2 mb-1">
        <div className="flex items-center gap-1.5 font-semibold text-primary">
          <FileText className="size-4 text-accent" />
          <span>Tailored CV: {resumeLabel}</span>
        </div>
        <span className="rounded-full bg-status-success/15 px-2 py-0.5 font-bold text-status-success text-xs">
          ATS Score: {atsScore}/100
        </span>
      </div>
      <p className="text-secondary mt-1">
        Target:{" "}
        <span className="font-medium text-primary">
          {jobTitle} @ {company}
        </span>
        {coveragePercent !== undefined
          ? ` · Required skills coverage: ${coveragePercent}%`
          : ""}
      </p>
      <p className="text-primary mt-1.5 text-[11px] leading-relaxed">{rationale}</p>
      {onOpenResume ? (
        <button
          type="button"
          onClick={onOpenResume}
          className="mt-2 inline-flex items-center gap-1 text-[11px] font-semibold text-accent hover:underline"
        >
          Inspect tailored version <ExternalLink className="size-3" />
        </button>
      ) : null}
    </div>
  );
}

export function SubmissionReceiptCard({
  jobTitle,
  company,
  confirmedAt,
  confirmationText,
  confirmationUrl,
  applicationId,
  onViewReceipt,
}: {
  jobTitle: string;
  company: string;
  confirmedAt: string;
  confirmationText?: string;
  confirmationUrl?: string;
  applicationId: string;
  onViewReceipt?: (applicationId: string) => void;
}) {
  return (
    <div className="rounded-xl border border-status-success/40 bg-status-success/5 p-4 shadow-2xs my-2.5 text-xs">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 font-semibold text-status-success">
            <Check className="size-4" />
            <span>Submission Confirmed</span>
          </div>
          <h3 className="font-bold text-primary mt-1 text-sm">
            {jobTitle} @ {company}
          </h3>
          <p className="text-muted-safe text-[11px] mt-0.5">
            Confirmed at: {confirmedAt}
          </p>
        </div>
        <span className="rounded-md bg-canvas border border-border-subtle px-2 py-1 text-[10px] font-mono text-secondary">
          App ID: {applicationId.slice(0, 8)}
        </span>
      </div>

      {confirmationText ? (
        <div className="mt-2.5 rounded bg-canvas border border-border-subtle p-2.5 text-secondary text-[11px]">
          <p className="font-medium text-primary mb-0.5">Vendor Receipt Proof:</p>
          <p className="italic">“{confirmationText}”</p>
        </div>
      ) : null}

      <div className="mt-3 flex items-center gap-2">
        {onViewReceipt ? (
          <button
            type="button"
            onClick={() => onViewReceipt(applicationId)}
            className="rounded-md bg-status-success text-white px-2.5 py-1 text-xs font-semibold hover:brightness-95 transition"
          >
            View submission details
          </button>
        ) : null}
        {confirmationUrl ? (
          <a
            href={confirmationUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-xs text-secondary hover:text-primary"
          >
            Receipt source <ExternalLink className="size-3" />
          </a>
        ) : null}
      </div>
    </div>
  );
}
