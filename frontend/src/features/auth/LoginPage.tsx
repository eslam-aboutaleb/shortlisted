/**
 * The sign-in page.
 *
 * The whole contract of this page is that a candidate ends up where they
 * were going: the router guard remembers the path it refused, and the form
 * returns them to it, so a sign-in is a detour rather than a reset to the
 * dashboard.
 *
 * Two kinds of failure are kept apart. A refusal from the server - an
 * unknown address, a wrong password - is shown in the server's own words,
 * because that message is the only thing the candidate has to act on. What
 * the browser can check for itself (an address with no `@`, a password that
 * was never typed) is refused before a request is made: a round trip
 * spent learning that is a round trip wasted.
 *
 * The page sits outside the app shell. A navigation shell for pages the
 * candidate cannot yet open would be a lie about what is available.
 */

import { useCallback, useState, type FormEvent } from "react";
import { useNavigate } from "@tanstack/react-router";

import { Button } from "@/components/ui/button";
import { Sparkles } from "@/components/ui/icons";
import { Input } from "@/components/ui/input";
import { ApiProblem, NetworkError } from "@/lib/api";
import { applySession, consumeDestination } from "@/lib/auth";

import { signIn } from "./api";

/** The fields this form owns; a server refusal about any other is not ours. */
type Field = "email" | "password";
type FieldErrors = Partial<Record<Field, string>>;

/**
 * Deliberately loose: a plausible address is enough to try, and the server
 * owns the final word. A pattern strict enough to be right here would reject
 * an address that the backend accepts, which is a candidate locked out of
 * their own account by a typo in a regular expression.
 */
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function LoginPage() {
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [refusal, setRefusal] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  /** Move focus to the first field the candidate has to fix. */
  const focusFirstInvalid = useCallback(() => {
    document.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
  }, []);

  const submit = useCallback(async () => {
    const localErrors = validate(email, password);
    setFieldErrors(localErrors);
    setRefusal(null);
    if (Object.keys(localErrors).length > 0) {
      // Focus the problem itself rather than the button that is still there.
      focusFirstInvalid();
      return;
    }

    setPending(true);
    try {
      const session = await signIn(email, password);
      // The token is stored before the navigation, so the page the candidate
      // lands on sends it on its very first request.
      applySession(session);
      void navigate({ to: consumeDestination() });
    } catch (error) {
      const serverErrors = fieldErrorsOf(error);
      setFieldErrors(serverErrors);
      setRefusal(messageOf(error));
      if (Object.keys(serverErrors).length > 0) focusFirstInvalid();
    } finally {
      setPending(false);
    }
  }, [email, password, navigate, focusFirstInvalid]);

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void submit();
  };

  return (
    <main
      id="main-content"
      className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10"
    >
      <div className="w-full max-w-md rounded-lg border border-border-subtle bg-raised p-6 shadow-sm sm:p-8">
        <div className="mb-6 flex h-11 w-11 items-center justify-center rounded-lg bg-accent text-accent-text shadow-sm">
          <Sparkles className="h-5 w-5" />
        </div>
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-accent">
          Welcome back to Job Agent
        </p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight">Sign in</h1>
        <p className="mt-2 text-sm leading-6 text-secondary">
          Sign in to continue managing your job search and applications.
        </p>

        {refusal ? (
          <div
            role="alert"
            className="mt-4 rounded-md border border-status-danger bg-status-danger-surface p-3 text-sm"
          >
            {refusal}
          </div>
        ) : null}

        <form
          aria-label="Sign in"
          onSubmit={onSubmit}
          noValidate
          className="mt-5 flex flex-col gap-4"
        >
          <TextField
            id="login-email"
            label="Email"
            type="email"
            autoComplete="email"
            value={email}
            error={fieldErrors.email}
            onChange={setEmail}
          />
          <TextField
            id="login-password"
            label="Password"
            type="password"
            autoComplete="current-password"
            value={password}
            error={fieldErrors.password}
            onChange={setPassword}
          />
          <Button type="submit" disabled={pending}>
            {pending ? "Signing in…" : "Sign in"}
          </Button>
        </form>
      </div>
    </main>
  );
}

function TextField({
  id,
  label,
  type,
  value,
  error,
  autoComplete,
  onChange,
}: {
  readonly id: string;
  readonly label: string;
  readonly type: "email" | "password";
  readonly value: string;
  readonly error?: string;
  readonly autoComplete: string;
  readonly onChange: (value: string) => void;
}) {
  const errorId = error ? `${id}-error` : undefined;
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        type={type}
        autoComplete={autoComplete}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={errorId}
        onChange={(event) => onChange(event.target.value)}
      />
      {/* Not a live region of its own: the form's summary is the one alert,
          so a screen reader is interrupted once per failed attempt rather
          than once per field. */}
      {error ? (
        <p id={errorId} className="mt-1 text-sm text-status-danger-label">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** The checks worth making before a request. */
function validate(email: string, password: string): FieldErrors {
  const errors: FieldErrors = {};
  if (!EMAIL_SHAPE.test(email.trim())) {
    errors.email = "Enter an email address, like you@example.com.";
  }
  if (!password) {
    errors.password = "Enter your password.";
  }
  return errors;
}

/** The server's per-field refusals, for the fields this form shows. */
function fieldErrorsOf(error: unknown): FieldErrors {
  if (!(error instanceof ApiProblem)) return {};
  const errors: FieldErrors = {};
  const email = error.fieldErrors.email;
  if (email) errors.email = email;
  const password = error.fieldErrors.password;
  if (password) errors.password = password;
  return errors;
}

/**
 * What to tell the candidate.
 *
 * A server refusal is quoted, not summarised. A network failure is the one
 * case that says so plainly, because the request never reached anyone who
 * could have refused it.
 */
function messageOf(error: unknown): string {
  if (error instanceof ApiProblem) return error.message;
  if (error instanceof NetworkError) return error.message;
  return "Signing in did not work. Try again.";
}
