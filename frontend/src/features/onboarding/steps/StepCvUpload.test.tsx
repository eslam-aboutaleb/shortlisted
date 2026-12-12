import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import "@/test/render";
import { server } from "@/test/server";

import { DEFAULT_DRAFT } from "../types";
import type { CandidateProfile, OnboardingDraft, ResumeSummary } from "../types";
import { StepCvUpload } from "./StepCvUpload";

const PROFILE: CandidateProfile = {
  full_name: "Ada Lovelace",
  email: "ada@example.com",
  phone: null,
  location_city: "Cairo",
  location_country: "Egypt",
  headline: "ML engineer",
  summary: "Builds things.",
  links: [],
  original_resume_id: "r1",
  extracted_at: "2026-11-01T10:00:00Z",
};

function resume(over: Partial<ResumeSummary> = {}): ResumeSummary {
  return {
    id: "r1",
    label: "Main CV",
    kind: "original",
    filename: "main.pdf",
    content_hash: "h",
    size_bytes: 10,
    is_scanned: false,
    page_count: 1,
    ...over,
  };
}

const NO_PROFILE = () =>
  HttpResponse.json(
    {
      type: "https://job-agent.local/problems/not_found",
      title: "Not found",
      status: 404,
      code: "profile",
      detail: "no profile yet; upload a CV first",
    },
    { status: 404 },
  );

let latest: OnboardingDraft = DEFAULT_DRAFT;

function Harness({ initial }: { readonly initial?: Partial<OnboardingDraft> }) {
  const [draft, setDraft] = useState<OnboardingDraft>({ ...DEFAULT_DRAFT, ...initial });
  latest = draft;
  return (
    <StepCvUpload
      draft={draft}
      errors={{}}
      onUpdate={(patch) => setDraft((current) => ({ ...current, ...patch }))}
      pollIntervalMs={20}
      parseTimeoutMs={400}
    />
  );
}

function mount(initial?: Partial<OnboardingDraft>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Harness initial={initial} />
    </QueryClientProvider>,
  );
}

const T = { timeout: 8000 };

function pdf(name = "cv.pdf") {
  return new File(["%PDF"], name, { type: "application/pdf" });
}

describe("StepCvUpload", () => {
  it("waits for the connected host without a false parsing timeout", async () => {
    let ready = false;
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.post("/api/resumes/r1/extract-profile", () =>
        HttpResponse.json({ resume_id: "r1", parsing_mode: "host" }),
      ),
      http.get("/api/profile", () => (ready ? HttpResponse.json(PROFILE) : NO_PROFILE())),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount();
    const picker = await screen.findByRole("combobox");
    await screen.findByRole("option", { name: /main cv/i });
    await userEvent.selectOptions(picker, "r1");
    expect(await screen.findByText(/ask your connected assistant/i)).toBeInTheDocument();
    ready = true;
    expect(await screen.findByTestId("extraction-review", {}, T)).toBeInTheDocument();
    expect(latest.profile?.full_name).toBe(PROFILE.full_name);
  });

  it("rejects an unsupported file type without calling the server", async () => {
    server.use(http.get("/api/resumes", () => HttpResponse.json([])));
    mount();
    const input = document.getElementById("cv-file") as HTMLInputElement;
    await userEvent.setup({ applyAccept: false }).upload(input, pdf("cv.txt"));
    expect(await screen.findByRole("alert", {}, T)).toHaveTextContent(
      /only pdf, doc and docx/i,
    );
  });

  it("uploads a CV, waits for parsing, then shows the extracted profile", async () => {
    let profileCalls = 0;
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume({ id: "resume-1" })])),
      http.post("/api/resumes", () =>
        HttpResponse.json({ id: "resume-1" }, { status: 201 }),
      ),
      http.get("/api/profile", () => {
        profileCalls += 1;
        return profileCalls < 3
          ? NO_PROFILE()
          : HttpResponse.json({ ...PROFILE, original_resume_id: "resume-1" });
      }),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount();
    await userEvent.upload(document.getElementById("cv-file") as HTMLInputElement, pdf());
    expect(await screen.findByTestId("extraction-review", {}, T)).toBeInTheDocument();
    expect(latest.resumeId).toBe("resume-1");
    expect(latest.resumeFilename).toBe("cv.pdf");
    expect(latest.profile?.full_name).toBe("Ada Lovelace");
    expect(profileCalls).toBeGreaterThanOrEqual(3);
  });

  it("accepts a dropped file", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume({ id: "resume-1" })])),
      http.post("/api/resumes", () =>
        HttpResponse.json({ id: "resume-1" }, { status: 201 }),
      ),
      http.get("/api/profile", () =>
        HttpResponse.json({ ...PROFILE, original_resume_id: "resume-1" }),
      ),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount();
    const zone = await screen.findByTestId("cv-drop-zone", {}, T);
    const file = pdf("dropped.pdf");
    const { fireEvent } = await import("@testing-library/react");
    fireEvent.dragOver(zone);
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(await screen.findByTestId("extraction-review", {}, T)).toBeInTheDocument();
    expect(latest.resumeFilename).toBe("dropped.pdf");
  });

  it("lists only readable original CVs in the saved picker", async () => {
    server.use(
      http.get("/api/resumes", () =>
        HttpResponse.json([
          resume(),
          resume({ id: "r2", label: "", filename: "scan.pdf", is_scanned: true }),
          resume({ id: "r3", kind: "TAILORED", filename: "t.pdf", label: "Tailored" }),
        ]),
      ),
    );
    mount();
    expect(await screen.findByRole("option", { name: "Main CV" }, T)).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "scan.pdf" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Tailored" })).toBeNull();
  });

  it("reuses the saved CV when the profile already came from it", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount();
    await screen.findByRole("option", { name: "Main CV" }, T);
    await userEvent.selectOptions(screen.getByLabelText(/choose an uploaded cv/i), "r1");
    expect(await screen.findByTestId("extraction-review", {}, T)).toBeInTheDocument();
    expect(latest.resumeId).toBe("r1");
  });

  it("starts extraction when the saved CV has no profile yet", async () => {
    let extracted = false;
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () =>
        extracted ? HttpResponse.json(PROFILE) : NO_PROFILE(),
      ),
      http.post("/api/resumes/r1/extract-profile", () => {
        extracted = true;
        return HttpResponse.json({ resume_id: "r1" });
      }),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount();
    await screen.findByRole("option", { name: "Main CV" }, T);
    await userEvent.selectOptions(screen.getByLabelText(/choose an uploaded cv/i), "r1");
    expect(await screen.findByTestId("extraction-review", {}, T)).toBeInTheDocument();
    expect(extracted).toBe(true);
  });

  it("shows the error when starting extraction fails", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () => NO_PROFILE()),
      http.post("/api/resumes/r1/extract-profile", () =>
        HttpResponse.json({ detail: "Extractor down." }, { status: 500 }),
      ),
    );
    mount();
    await screen.findByRole("option", { name: "Main CV" }, T);
    await userEvent.selectOptions(screen.getByLabelText(/choose an uploaded cv/i), "r1");
    expect(await screen.findByRole("alert", {}, T)).toBeInTheDocument();
  });

  it("clears the draft when the saved-CV choice is emptied", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf", profile: PROFILE });
    await screen.findByRole("option", { name: "Main CV" }, T);
    await userEvent.selectOptions(screen.getByLabelText(/choose an uploaded cv/i), "");
    await waitFor(() => expect(latest.resumeId).toBeNull());
    expect(latest.profile).toBeNull();
    expect(screen.getByTestId("cv-drop-zone")).toBeInTheDocument();
  });

  it("stops polling and offers retry when the server recorded a failure", async () => {
    let retried = false;
    server.use(
      http.get("/api/resumes", () =>
        HttpResponse.json([
          resume({ extraction_error: retried ? null : "Model refused the CV." }),
        ]),
      ),
      http.get("/api/profile", () => NO_PROFILE()),
      http.post("/api/resumes/r1/extract-profile", () => {
        retried = true;
        return HttpResponse.json({ resume_id: "r1" });
      }),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf" });
    expect(await screen.findByTestId("parse-failure-detail", {}, T)).toHaveTextContent(
      "Model refused the CV.",
    );
    await userEvent.click(screen.getByRole("button", { name: /retry extraction/i }));
    await waitFor(() => expect(retried).toBe(true));
    await waitFor(() => expect(screen.queryByTestId("parse-failure-detail")).toBeNull());
  });

  it("reports a failed retry and lets the candidate choose another CV", async () => {
    server.use(
      http.get("/api/resumes", () =>
        HttpResponse.json([resume({ extraction_error: "Bad CV." })]),
      ),
      http.get("/api/profile", () => NO_PROFILE()),
      http.post("/api/resumes/r1/extract-profile", () =>
        HttpResponse.json({ detail: "Still broken." }, { status: 500 }),
      ),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf" });
    await userEvent.click(
      await screen.findByRole("button", { name: /retry extraction/i }, T),
    );
    await waitFor(() =>
      expect(screen.getByTestId("parse-failure-detail").textContent).not.toBe("Bad CV."),
    );
    await userEvent.click(screen.getByRole("button", { name: /choose a different cv/i }));
    expect(await screen.findByTestId("cv-drop-zone", {}, T)).toBeInTheDocument();
    expect(latest.resumeId).toBeNull();
  });

  it("gives up with a plain message when parsing outlasts the timeout", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () => NO_PROFILE()),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf" });
    expect(
      await screen.findByText(/taking longer than expected/i, {}, T),
    ).toBeInTheDocument();
  });

  it("times out when the profile exists but belongs to another CV", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([resume()])),
      http.get("/api/profile", () =>
        HttpResponse.json({ ...PROFILE, original_resume_id: "other" }),
      ),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf" });
    expect(
      await screen.findByText(/taking longer than expected/i, {}, T),
    ).toBeInTheDocument();
  });

  it("keeps waiting when the resume list is down during the failure check", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json({ detail: "x" }, { status: 500 })),
      http.get("/api/profile", () => NO_PROFILE()),
    );
    mount({ resumeId: "r1", resumeFilename: "main.pdf" });
    expect(
      await screen.findByText(/taking longer than expected/i, {}, T),
    ).toBeInTheDocument();
    expect(screen.getByText(/saved cvs could not be loaded/i)).toBeInTheDocument();
  });

  it("says when no readable CV is saved", async () => {
    server.use(http.get("/api/resumes", () => HttpResponse.json([])));
    mount();
    expect(
      await screen.findByText(/no readable original cvs/i, {}, T),
    ).toBeInTheDocument();
  });
});
