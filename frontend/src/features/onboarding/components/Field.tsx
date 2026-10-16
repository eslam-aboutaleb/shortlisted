/**
 * Labelled form controls for the onboarding wizard.
 *
 * Every control renders a real `<label htmlFor>`, and every error
 * is tied to its control through `aria-describedby` plus
 * `aria-invalid`, so a screen reader announces the message when the
 * field is focused. The error element carries `role="alert"` so a
 * failed submit is announced without focus moving first.
 */

import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";

interface FieldWrapperProps {
  readonly id: string;
  readonly label: string;
  readonly error?: string;
  readonly hint?: string;
  readonly children: (describedBy: string | undefined) => ReactNode;
}

function FieldWrapper({ id, label, error, hint, children }: FieldWrapperProps) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;

  return (
    <div className="mb-4">
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      {hint ? (
        <p id={hintId} className="mb-1 text-xs text-muted-safe">
          {hint}
        </p>
      ) : null}
      {children(describedBy)}
      {error ? (
        <p id={errorId} role="alert" className="mt-1 text-sm text-status-danger-label">
          {error}
        </p>
      ) : null}
    </div>
  );
}

interface TextFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  readonly id: string;
  readonly label: string;
  readonly error?: string;
  readonly hint?: string;
}

export function TextField({ id, label, error, hint, ...inputProps }: TextFieldProps) {
  return (
    <FieldWrapper id={id} label={label} error={error} hint={hint}>
      {(describedBy) => (
        <input
          id={id}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          className="w-full rounded-md border border-border bg-input-background px-3 py-2 text-sm"
          {...inputProps}
        />
      )}
    </FieldWrapper>
  );
}

interface TextAreaFieldProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  readonly id: string;
  readonly label: string;
  readonly error?: string;
  readonly hint?: string;
}

export function TextAreaField({
  id,
  label,
  error,
  hint,
  ...textareaProps
}: TextAreaFieldProps) {
  return (
    <FieldWrapper id={id} label={label} error={error} hint={hint}>
      {(describedBy) => (
        <textarea
          id={id}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          className="w-full rounded-md border border-border bg-input-background px-3 py-2 text-sm"
          {...textareaProps}
        />
      )}
    </FieldWrapper>
  );
}

interface NumberFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  readonly id: string;
  readonly label: string;
  readonly error?: string;
  readonly hint?: string;
}

export function NumberField({ id, label, error, hint, ...inputProps }: NumberFieldProps) {
  return (
    <FieldWrapper id={id} label={label} error={error} hint={hint}>
      {(describedBy) => (
        <input
          id={id}
          type="number"
          inputMode="numeric"
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          className="w-full rounded-md border border-border bg-input-background px-3 py-2 text-sm"
          {...inputProps}
        />
      )}
    </FieldWrapper>
  );
}

interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  readonly id: string;
  readonly label: string;
  readonly error?: string;
  readonly hint?: string;
  readonly options: ReadonlyArray<{
    readonly value: string;
    readonly label: string;
  }>;
}

export function SelectField({
  id,
  label,
  error,
  hint,
  options,
  ...selectProps
}: SelectFieldProps) {
  return (
    <FieldWrapper id={id} label={label} error={error} hint={hint}>
      {(describedBy) => (
        <select
          id={id}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          className="w-full rounded-md border border-border bg-input-background px-3 py-2 text-sm"
          {...selectProps}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      )}
    </FieldWrapper>
  );
}

/** A step-level error summary, announced as an alert. */
export function ErrorSummary({
  errors,
  onFixResume,
}: {
  errors: Record<string, string>;
  onFixResume?: () => void;
}) {
  const messages = Object.values(errors);
  if (messages.length === 0) return null;
  return (
    <div
      role="alert"
      aria-label="Fix these before continuing"
      className="mb-4 rounded-md border border-status-danger bg-status-danger-surface p-4"
    >
      {/* An `h2`, not an `h3`: the summary renders above the step's own
          heading, so a level-three heading here would be the first
          heading on the page after the `h1` and skip a level. The alert
          role and the label already announce it; the heading only has
          to keep the outline well-formed. */}
      <h2 className="text-sm font-semibold">Fix these before continuing</h2>
      <ul className="mt-1 list-disc pl-5 text-sm">
        {messages.map((message) => (
          <li key={message}>{message}</li>
        ))}
      </ul>
      {errors.resume && onFixResume ? (
        <button
          type="button"
          onClick={onFixResume}
          className="mt-3 rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
        >
          Choose or upload a CV
        </button>
      ) : null}
    </div>
  );
}
