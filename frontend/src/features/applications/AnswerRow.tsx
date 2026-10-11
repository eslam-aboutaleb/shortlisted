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
 */

import { StatusBadge } from "@/components/ui/status-badge";
import type { AnswerPayload, CareerFact, FieldPayload } from "@/lib/api";

import {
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
}: {
  field: FieldPayload;
  persisted: AnswerPayload | null;
  facts: Map<string, CareerFact>;
  onEdit: (field: FieldPayload) => void;
  editing: boolean;
}) {
  const origin = effectiveOrigin(field, persisted);
  const value = effectiveValue(field, persisted);
  const displayValue = formatFieldValue(field.kind, value);
  const badge = originBadge(origin);
  const answered = isAnswered(field, persisted);
  const source = sourceLine(field, origin, facts);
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
    <tr>
      <td className="align-top">
        <span className="font-medium">{field.label}</span>
        {field.required ? (
          <span className="ml-1 text-xs text-muted-safe">(required)</span>
        ) : null}
        {showQuestion ? <p className="mt-1 text-xs text-muted-safe">{question}</p> : null}
      </td>
      <td className="align-top">
        <span className="block">{answered ? displayValue : "No answer yet"}</span>
        <p className="mt-1 text-xs text-secondary">{source}</p>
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
