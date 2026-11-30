import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import "@/test/render";

import { SelectedCvProbe } from "./SelectedCvProbe";

const RESUMES = [
  { id: "r1", label: "", kind: "original", filename: "cv.pdf" },
  { id: "r2", label: "Main CV", kind: "original", filename: "main.pdf" },
  { id: "r3", label: "Tailored", kind: "tailored", filename: "t.pdf" },
];

describe("SelectedCvProbe", () => {
  it("lists only original CVs and runs the test on the chosen one with trimmed fields", async () => {
    let sent: { resume_id?: string; expected_fields?: string[] } = {};
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/connections/cv_parser/functional-test", async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return HttpResponse.json({
          service_type: "cv_parser",
          status: "ok",
          message: "All fields were found.",
          provider: "local parser",
          observed_at: "2026-10-17T10:00:00Z",
        });
      }),
    );
    const onComplete = vi.fn().mockResolvedValue(undefined);
    render(<SelectedCvProbe disabled={false} onComplete={onComplete} />);
    const user = userEvent.setup();
    expect(screen.queryByLabelText("CV to test")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Test selected CV" }));
    expect(await screen.findByRole("option", { name: "cv.pdf" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Main CV" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Tailored" })).not.toBeInTheDocument();
    const run = screen.getByRole("button", { name: "Run CV test" });
    expect(run).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("CV to test"), "r2");
    await user.type(
      screen.getByLabelText(/Fields to corroborate/),
      "  Python  {Enter}{Enter}Cairo ",
    );
    await user.click(run);
    expect(await screen.findByText("All fields were found.")).toBeInTheDocument();
    expect(
      screen.getByText(/Functional test · Selected document only · local parser/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Observed /)).toBeInTheDocument();
    expect(sent).toEqual({ resume_id: "r2", expected_fields: ["Python", "Cairo"] });
    expect(onComplete).toHaveBeenCalledTimes(1);
    await user.type(screen.getByLabelText(/Fields to corroborate/), "x");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("asks for an upload when there is no original CV", async () => {
    server.use(http.get("*/api/resumes", () => HttpResponse.json([RESUMES[2]])));
    render(<SelectedCvProbe disabled={false} onComplete={() => Promise.resolve()} />);
    await userEvent.click(screen.getByRole("button", { name: "Test selected CV" }));
    expect(await screen.findByText("Upload an original CV first.")).toBeInTheDocument();
  });

  it("shows why the CV list could not be loaded", async () => {
    server.use(
      http.get("*/api/resumes", () =>
        HttpResponse.json({ detail: "Resumes are unavailable" }, { status: 500 }),
      ),
    );
    render(<SelectedCvProbe disabled={false} onComplete={() => Promise.resolve()} />);
    await userEvent.click(screen.getByRole("button", { name: "Test selected CV" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("shows the failure and does not report completion when the test fails", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json([RESUMES[0]])),
      http.post("*/api/connections/cv_parser/functional-test", () =>
        HttpResponse.json({ detail: "Parser crashed" }, { status: 500 }),
      ),
    );
    const onComplete = vi.fn();
    render(<SelectedCvProbe disabled={false} onComplete={onComplete} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Test selected CV" }));
    await user.selectOptions(await screen.findByLabelText("CV to test"), "r1");
    await user.type(screen.getByLabelText(/Fields to corroborate/), "Python");
    await user.click(screen.getByRole("button", { name: "Run CV test" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(onComplete).not.toHaveBeenCalled();
  });

  it("disables every control while the connection is disabled", () => {
    render(<SelectedCvProbe disabled onComplete={() => Promise.resolve()} />);
    expect(screen.getByRole("button", { name: "Test selected CV" })).toBeDisabled();
  });
});
