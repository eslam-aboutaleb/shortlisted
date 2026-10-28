import type { SubmissionPreview } from "@/lib/api";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";

export function SubmissionPreviewDialog({
  preview,
  onClose,
  onConfirm,
  pending,
}: {
  preview: SubmissionPreview | null;
  onClose: () => void;
  onConfirm: () => void;
  pending: boolean;
}) {
  const snapshot = preview?.snapshot;
  return (
    <Dialog
      open={Boolean(preview)}
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Review final submission</DialogTitle>
          <DialogDescription>
            Confirm these exact saved values and attached CV for this application.
            Changing a value requires a new review.
          </DialogDescription>
        </DialogHeader>
        {snapshot ? (
          <div className="space-y-4 break-words text-sm">
            <p>
              <strong>Employer:</strong> {snapshot.employer}
            </p>
            <p>
              <strong>Recipient:</strong> {snapshot.recipient}
            </p>
            <p>
              <strong>CV:</strong> {snapshot.resume_label ?? "No CV attached"}
            </p>
            {snapshot.resume_hash ? (
              <p className="text-xs text-secondary">
                CV content hash: {snapshot.resume_hash}
              </p>
            ) : null}
            <ul className="space-y-3" aria-label="Exact answers to be submitted">
              {snapshot.fields.map((field) => (
                <li
                  key={field.field_id}
                  className="rounded-md border border-border-subtle p-3"
                >
                  <p className="font-semibold">
                    {field.label}
                    {field.required ? " (required)" : ""}
                  </p>
                  <p className="whitespace-pre-wrap">
                    {field.resume_id
                      ? (snapshot.resume_label ?? field.resume_id)
                      : field.answer || "Unanswered"}
                  </p>
                  <p className="text-xs text-secondary">
                    {field.category} · {field.origin}
                  </p>
                </li>
              ))}
            </ul>
            <details>
              <summary>Values currently visible on the employer form</summary>
              <ul>
                {snapshot.observed_fields.map((field) => (
                  <li key={field.id}>
                    {field.label}: {field.value || "Blank"}
                  </li>
                ))}
              </ul>
            </details>
            <p>Attached documents: {snapshot.attachments.length}</p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={onClose}
                disabled={pending}
                className="rounded-md border border-border px-3 py-2"
              >
                Back to editing
              </button>
              <button
                type="button"
                onClick={onConfirm}
                disabled={pending}
                className="rounded-md bg-accent px-3 py-2 text-white disabled:opacity-50"
              >
                {pending ? "Submitting…" : "Confirm and submit this application"}
              </button>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
