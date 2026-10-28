/**
 * Editing one answer, with the evidence it came from (spec §41).
 *
 * Editing marks the answer as the candidate's: once a person has
 * typed a value, the screen stops attributing it to the CV or
 * to the model, because the truthfulness rule is about who is
 * standing behind a claim (spec §16). The editor therefore shows
 * the evidence a generated answer was written from *before* the
 * edit, so the candidate can see what they are correcting.
 *
 * An answer with no stored row has no id to patch, so saving one
 * of those writes the candidate's answers as a draft instead -
 * the API exposes no other way to store a value the planner
 * never persisted.
 *
 * A field the agent drafted opens with that draft in the box: it
 * is the best text on offer for a question the documents could
 * not answer, and confirming it is a save like any other.
 *
 * A refusal is shown in the backend's own words. When the 422 names
 * this field in its `errors[]`, that message is bound to the control
 * it is about, so a screen reader reaches it from the textarea rather
 * than leaving it as a floating paragraph above the button.
 */

import { useId, useState } from "react";

import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  ApiProblem,
  type AnswerPayload,
  type CareerFact,
  type FieldPayload,
} from "@/lib/api";

import { effectiveDraft, effectiveOrigin, effectiveValue, originBadge } from "./types";

export function AnswerEditor({
  field,
  persisted,
  facts,
  onCancel,
  onSave,
}: {
  field: FieldPayload;
  persisted: AnswerPayload | null;
  facts: Map<string, CareerFact>;
  onCancel: () => void;
  onSave: (value: string) => Promise<void>;
}) {
  const fieldId = useId();
  // The agent's draft is the starting text when there is nothing else:
  // confirming a draft the candidate agrees with should be one save, not
  // a blank box they have to paste into. Saving marks the answer theirs
  // either way, which is what takes the field out of the draft state.
  const [value, setValue] = useState(
    () => effectiveValue(field, persisted) || effectiveDraft(field, persisted),
  );
  const [error, setError] = useState<string | null>(null);
  // The 422's `errors[]` entry for *this* field, when the backend sent
  // one. `ApiProblem` parses those into `fieldErrors`, and a refusal
  // that names the field is only actionable if the message sits beside
  // the control it is about — the same binding the settings form makes.
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const origin = effectiveOrigin(field, persisted);
  const grounded = origin === "GENERATED_FROM_CV_AND_JD" || origin === "CV_FACT";
  const evidence = field.evidence_ids
    .map((id) => facts.get(id))
    .filter((fact): fact is CareerFact => fact !== undefined);

  const save = async () => {
    if (field.required && value.trim().length === 0) {
      setError(
        "This question is required, so it cannot be left blank. If the form lets you skip it, say so here instead.",
      );
      return;
    }
    setError(null);
    setFieldError(null);
    setFailure(null);
    setSaving(true);
    try {
      await onSave(value);
    } catch (cause) {
      const problem = cause instanceof ApiProblem ? cause : null;
      setFieldError(problem?.fieldErrors[field.field_id] ?? null);
      setFailure(
        problem?.message ??
          (cause instanceof Error ? cause.message : "The answer could not be saved."),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <section
      aria-label={`Edit ${field.label}`}
      className="rounded-lg border border-border bg-raised p-4"
    >
      <h2 className="text-sm font-semibold">{field.label}</h2>
      <p className="mt-1 text-xs text-secondary">
        {originBadge(origin).label} · editing makes this answer yours
      </p>
      {effectiveDraft(field, persisted) ? (
        <p className="mt-1 text-xs text-secondary">
          Started from the agent&rsquo;s draft, which your documents could not confirm.
          Saving makes this answer yours.
        </p>
      ) : null}

      {grounded && evidence.length > 0 ? (
        <section
          aria-label="Evidence this answer was generated from"
          className="mt-3 rounded-md border border-border-subtle p-3"
        >
          <h3 className="text-xs font-semibold">
            Evidence this answer was generated from
          </h3>
          <ul className="mt-1 space-y-1 text-xs text-secondary">
            {evidence.map((fact) => (
              <li key={fact.id}>
                <span className="font-medium">{fact.title}</span>
                {fact.evidence[0]?.excerpt ? (
                  <span> — &ldquo;{fact.evidence[0].excerpt}&rdquo;</span>
                ) : null}
              </li>
            ))}
            <li>Job requirements</li>
          </ul>
        </section>
      ) : null}

      <div className="mt-3">
        <Label htmlFor={fieldId} className="text-sm">
          Your answer
        </Label>
        <Textarea
          id={fieldId}
          autoFocus
          value={value}
          rows={3}
          aria-invalid={error !== null || fieldError !== null}
          aria-describedby={
            error !== null
              ? `${fieldId}-error`
              : fieldError !== null
                ? `${fieldId}-field-error`
                : undefined
          }
          onChange={(event) => {
            setValue(event.target.value);
            if (error !== null) setError(null);
          }}
          className="mt-1"
        />
      </div>

      {error !== null ? (
        <p
          id={`${fieldId}-error`}
          role="alert"
          className="mt-2 text-sm text-status-danger"
        >
          {error}
        </p>
      ) : null}
      {fieldError !== null ? (
        <p
          id={`${fieldId}-field-error`}
          role="alert"
          className="mt-2 text-sm text-status-danger"
        >
          {fieldError}
        </p>
      ) : null}
      {failure !== null ? (
        <p role="alert" className="mt-2 text-sm text-status-danger">
          {failure}
        </p>
      ) : null}

      <div className="mt-3 flex gap-2">
        <button
          type="button"
          onClick={() => void save()}
          disabled={saving}
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
        >
          {saving ? "Saving" : "Save answer"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-hover"
        >
          Cancel edit
        </button>
      </div>
    </section>
  );
}
