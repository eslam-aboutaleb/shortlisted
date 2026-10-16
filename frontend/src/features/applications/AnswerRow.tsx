/**
 * One answer in the review table (spec §41).
 *
 * A row shows four things and hides nothing: the question as
 * the ATS words it, the value that would be sent, the origin
 * badge saying whose answer it is, and the source line saying
 * what it was derived from. The Edit action is per row rather
 * than per screen, because a candidate who disagrees with one
 * answer must be able to fix that answer without being invited
 * to rewrite the form.
 *
 * A field that keeps Submit shut is marked in red and named in
 * words, so the table answers "what is still missing?" without
 * the candidate cross-referencing the readiness panel. The
 * agent's draft, when a question got one, sits in the same row:
 * it is the only thing there is to read on a question the
 * documents could not answer, and it is labelled as a draft
 * because it is a proposal the candidate still has to stand
 * behind.
 */

import { StatusBadge } from "@/components/ui/status-badge";
import { cn } from "@/lib/utils";
import type { AnswerPayload, CareerFact, FieldPayload } from "@/lib/api";

import {
  effectiveDraft,
  effectiveOrigin,
  effectiveValue,
  isAnswered,
  originBadge,
  sourceLine,
} from "./types";

/** The badge tone each origin carries. */
const BADGE_TONE = {
  success: "success",
  info: "info",
  action: "action",
  uncertain: "uncertain",
} as const;

export function AnswerRow({
  field,
  persisted,
  facts,
  onEdit,
  editing,
  blocked = null,
}: {
  field: FieldPayload;
  persisted: AnswerPayload | null;
  facts: Map<string, CareerFact>;
  onEdit: (field: FieldPayload) => void;
  editing: boolean;
  /** Why this row keeps Submit shut, or null when it does not. */
  blocked?: string | null;
}) {
  const origin = effectiveOrigin(field, persisted);
  const value = effectiveValue(field, persisted);
  const displayValue = formatFieldValue(field.kind, value);
  const badge = originBadge(origin);
  const answered = isAnswered(field, persisted);
  const draft = effectiveDraft(field, persisted);
  const source = sourceLine(field, origin, facts, draft);
  // The question as the form words it, when the stored answer
  // carries one that says something the label does not. A
  // repeated line is noise, and noise in a column the candidate
  // is reading to make a decision is a cost.
  const question = persisted?.question_text;
  const showQuestion =
    question !== undefined &&
    question !== field.field_id &&
    question !== field.label &&
    question.length > 0;

  return (
    <tr className={blocked !== null ? "bg-status-danger-surface" : undefined}>
      <td
        className={cn("align-top", blocked !== null && "border-l-2 border-status-danger")}
      >
        <span className="font-medium">{field.label}</span>
        {field.required ? (
          <span className="ml-1 text-xs text-muted-safe">(required)</span>
        ) : null}
        {showQuestion ? <p className="mt-1 text-xs text-muted-safe">{question}</p> : null}
      </td>
      <td className="align-top">
        {answered ? (
          <span className="block">{displayValue}</span>
        ) : (
          <span
            className={cn(
              "block",
              blocked !== null ? "font-medium text-status-danger" : undefined,
            )}
          >
            No answer yet
          </span>
        )}
        {draft ? (
          <div className="mt-2 rounded-md border border-status-danger p-2">
            <p className="text-xs font-semibold text-status-danger">
              Draft from the agent — not your answer
            </p>
            <p className="mt-1 text-sm">{draft}</p>
            {field.note ? (
              <p className="mt-1 text-xs text-secondary">{field.note}</p>
            ) : null}
          </div>
        ) : null}
        <p className="mt-1 text-xs text-secondary">{source}</p>
        {blocked !== null ? (
          <p className="mt-1 text-xs font-medium text-status-danger">{blocked}</p>
        ) : null}
      </td>
      <td className="align-top">
        <StatusBadge status={BADGE_TONE[badge.tone]}>{badge.label}</StatusBadge>
      </td>
      <td className="align-top">
        <button
          type="button"
          aria-label={`Edit ${field.label}`}
          aria-expanded={editing}
          onClick={() => onEdit(field)}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Edit
        </button>
      </td>
    </tr>
  );
}

function formatFieldValue(kind: string, value: string): string {
  if (kind !== "MULTISELECT") return value;
  try {
    const parsed: unknown = JSON.parse(value);
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === "string").join(", ")
      : value;
  } catch {
    return value;
  }
}
