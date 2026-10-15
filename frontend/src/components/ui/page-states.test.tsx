/**
 * The error state's contract, asserted at the component
 * level.
 *
 * The E2E error paths cover what the current pages can
 * produce. The codes below belong to pages F2 (jobs),
 * F4 (applications) and F5 (browser execution) build;
 * they are asserted here so the contract is pinned
 * before those phases land, and their e2e specs enable
 * then.
 *
 * That contract lives here, beside the component in
 * `ui/page-states.tsx` it describes; the old layout
 * re-export is gone.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ApiProblem, NetworkError } from "@/lib/api";

import { ErrorState } from "./page-states";

function problem(body: {
  status: number;
  code: string;
  detail: string;
  trace_id?: string;
  rule?: string;
  prompt?: string;
}) {
  return new ApiProblem({
    type: `https://job-agent.local/problems/${body.code}`,
    title: "Error",
    ...body,
  });
}

describe("ErrorState", () => {
  it("names the rule that refused a blocked action", () => {
    render(
      <ErrorState
        error={problem({
          status: 403,
          code: "blocked",
          detail: "The upload was refused by policy.",
          rule: "resume.file_type",
        })}
      />,
    );
    expect(screen.getByText("Blocked by policy")).toBeInTheDocument();
    expect(screen.getByText("resume.file_type")).toBeInTheDocument();
  });

  it("shows the prompt when the workflow waits on the user", () => {
    // Submission could not be confirmed: the user must
    // check the ATS and say what happened.
    render(
      <ErrorState
        error={problem({
          status: 409,
          code: "needs_user_action",
          detail: "Submission could not be confirmed.",
          prompt:
            "Open the ATS and check whether the application was submitted, then tell me what you see.",
        })}
      />,
    );
    expect(screen.getByText("Waiting for you")).toBeInTheDocument();
    expect(screen.getByText(/open the ats and check/i)).toBeInTheDocument();
  });

  it("shows the trace id for a server error", () => {
    render(
      <ErrorState
        error={problem({
          status: 500,
          code: "internal_error",
          detail: "The readiness check failed.",
          trace_id: "trace-123",
        })}
      />,
    );
    expect(screen.getByText("Something went wrong")).toBeInTheDocument();
    expect(screen.getByText("trace-123")).toBeInTheDocument();
  });

  it("labels a not-yet-implemented endpoint", () => {
    render(
      <ErrorState
        error={problem({
          status: 501,
          code: "not_implemented",
          detail: "GET /api/jobs is declared but not yet implemented.",
        })}
      />,
    );
    expect(screen.getByText("Not available yet")).toBeInTheDocument();
  });

  it("shows the specific detail for an expired job (F2)", () => {
    render(
      <ErrorState
        error={problem({
          status: 410,
          code: "job_expired",
          detail: "This job has expired.",
        })}
      />,
    );
    expect(screen.getByText("This job has expired.")).toBeInTheDocument();
  });

  it("shows the specific detail for a duplicate application (F4)", () => {
    render(
      <ErrorState
        error={problem({
          status: 409,
          code: "duplicate_application",
          detail: "An application to this job already exists.",
        })}
      />,
    );
    expect(
      screen.getByText("An application to this job already exists."),
    ).toBeInTheDocument();
  });

  it("names a network failure specifically", () => {
    render(<ErrorState error={new NetworkError()} />);
    expect(screen.getByText("Something went wrong")).toBeInTheDocument();
    expect(screen.getByText("The API is unreachable.")).toBeInTheDocument();
  });

  it("renders an unexpected error without crashing", () => {
    render(<ErrorState error={new Error("Unexpected")} />);
    expect(screen.getByText("Something went wrong")).toBeInTheDocument();
    expect(screen.getByText("Unexpected")).toBeInTheDocument();
  });
});
