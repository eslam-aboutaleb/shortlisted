import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderInRouter } from "@/test/render";
import type { JobDetail } from "@/lib/api";

import { JobResumeCoach } from "./JobResumeCoach";
import { resumeCoachApi } from "./resume-coach-api";

const WAIT = { timeout: 8_000 };
const JOB = { id: "job-1" } as JobDetail;

const RESUMES = [
  {
    id: "r1",
    label: "Main CV",
    kind: "ORIGINAL",
    filename: "main.pdf",
    is_scanned: false,
  },
  { id: "r2", label: "", kind: "original", filename: "scan.pdf", is_scanned: true },
  { id: "r3", label: "Tailored", kind: "tailored", filename: "t.pdf", is_scanned: false },
];

const RATING = {
  resume_id: "r1",
  job_id: "job-1",
  job_title: "ML Engineer",
  company: "Example Labs",
  score: 72,
  required_coverage: 80,
  preferred_coverage: 40,
  summary: "Mostly evidenced.",
  requirements: [
    {
      id: "a",
      kind: "required",
      text: "Python",
      status: "supported",
      evidence_quote: "Built Python services",
      explanation: "Shown directly.",
      recommendation: "",
    },
    {
      id: "b",
      kind: "required",
      text: "Kubernetes",
      status: "not_found",
      evidence_quote: "",
      explanation: "Not in the CV.",
      recommendation: "Add it if true.",
    },
    {
      id: "c",
      kind: "preferred",
      text: "Rust",
      status: "partial",
      evidence_quote: "",
      explanation: "Side project.",
      recommendation: "",
    },
    {
      id: "d",
      kind: "preferred",
      text: "Go",
      status: "unclear",
      evidence_quote: "",
      explanation: "Ambiguous.",
      recommendation: "",
    },
  ],
};

const TAILORED = {
  resume_id: "t9",
  label: "Tailored for Example Labs",
  filename: "tailored.pdf",
  kind: "tailored",
  parent_resume_id: "r1",
  job_id: "job-1",
  version_id: "v1",
  tailored_text: "Tailored body text",
  rationale: "Moved ML work first.",
  claim_report: {},
  ats_report: { valid: true },
};

async function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  await renderInRouter(
    <QueryClientProvider client={client}>
      <JobResumeCoach job={JOB} />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

afterEach(() => vi.restoreAllMocks());

describe("JobResumeCoach", () => {
  it("sends the user to upload when there is no original CV", async () => {
    server.use(http.get("*/api/resumes", () => HttpResponse.json([RESUMES[2]])));
    await mount();
    expect(
      await screen.findByText(/Upload an original CV before rating/, {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage resumes" })).toHaveAttribute(
      "href",
      "/resumes",
    );
    expect(screen.queryByRole("button", { name: "Rate CV fit" })).not.toBeInTheDocument();
  });

  it("shows the server's reason when CVs cannot be loaded", async () => {
    server.use(
      http.get("*/api/resumes", () =>
        HttpResponse.json({ detail: "CVs unavailable" }, { status: 500 }),
      ),
    );
    await mount();
    expect(await screen.findByText(/CVs unavailable/, {}, WAIT)).toBeInTheDocument();
  });

  it("offers originals only and blocks rating a scanned CV", async () => {
    server.use(http.get("*/api/resumes", () => HttpResponse.json(RESUMES)));
    const user = await mount();
    expect(
      await screen.findByRole("option", { name: "Main CV" }, WAIT),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "scan.pdf (scanned; text unavailable)" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Tailored" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rate CV fit" })).toBeDisabled();
    await user.selectOptions(screen.getByRole("combobox"), "r2");
    expect(screen.getByRole("button", { name: "Rate CV fit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Create tailored CV" })).toBeDisabled();
  });

  it("rates the chosen CV and lists each requirement with its evidence", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/rating", () => HttpResponse.json(RATING)),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Rate CV fit" }));
    expect(
      await screen.findByText("CV evidence coverage: 72/100", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("Required criteria: 80% evidenced")).toBeInTheDocument();
    expect(screen.getByText("Preferred criteria: 40% evidenced")).toBeInTheDocument();
    expect(screen.getByText("Evidence found")).toBeInTheDocument();
    expect(screen.getByText("Not shown in this CV")).toBeInTheDocument();
    expect(screen.getByText("Partly evidenced")).toBeInTheDocument();
    expect(screen.getByText("Needs review")).toBeInTheDocument();
    expect(screen.getByText(/Built Python services/)).toBeInTheDocument();
    expect(screen.getByText("Suggestion: Add it if true.")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox"), "");
    expect(screen.queryByText("CV evidence coverage: 72/100")).not.toBeInTheDocument();
  });

  it("calls an unscored review an evidence review and omits missing coverage", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/rating", () =>
        HttpResponse.json({
          ...RATING,
          score: null,
          required_coverage: null,
          preferred_coverage: null,
          requirements: [],
        }),
      ),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Rate CV fit" }));
    expect(await screen.findByText("CV evidence review", {}, WAIT)).toBeInTheDocument();
    expect(screen.queryByText(/Required criteria/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Preferred criteria/)).not.toBeInTheDocument();
  });

  it("shows the reason a rating failed", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/rating", () =>
        HttpResponse.json({ detail: "Provider is not configured" }, { status: 503 }),
      ),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Rate CV fit" }));
    expect(
      await screen.findByText(/Provider is not configured/, {}, WAIT),
    ).toBeInTheDocument();
  });

  it("tailors with the typed instructions, then reports the ATS check and review text", async () => {
    let sent: { instructions?: string } = {};
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/tailoring", async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return HttpResponse.json(TAILORED);
      }),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.type(
      screen.getByLabelText("Optional tailoring instructions"),
      "Lead with ML",
    );
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    expect(await screen.findByText("Tailored CV created", {}, WAIT)).toBeInTheDocument();
    expect(sent.instructions).toBe("Lead with ML");
    expect(screen.getByText(/ATS format check: passed/)).toBeInTheDocument();
    expect(screen.getByText("Moved ML work first.")).toBeInTheDocument();
    expect(screen.getByText("Tailored body text")).toBeInTheDocument();
  });

  it("does not claim the ATS check passed when the report is not valid", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/tailoring", () =>
        HttpResponse.json({ ...TAILORED, ats_report: { valid: false }, rationale: "" }),
      ),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    expect(
      await screen.findByText(/ATS format check: not confirmed/, {}, WAIT),
    ).toBeInTheDocument();
  });

  it("shows the reason tailoring failed", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/tailoring", () =>
        HttpResponse.json({ detail: "Claim check refused the draft" }, { status: 422 }),
      ),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    expect(
      await screen.findByText(/Claim check refused the draft/, {}, WAIT),
    ).toBeInTheDocument();
  });

  it("downloads the tailored PDF under its own filename", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/tailoring", () =>
        HttpResponse.json(TAILORED),
      ),
      http.get(
        "*/api/resumes/t9/file",
        () =>
          new HttpResponse("%PDF-1.4", {
            headers: { "Content-Type": "application/pdf" },
          }),
      ),
    );
    const created = vi.fn(() => "blob:fake");
    const revoked = vi.fn();
    Object.assign(URL, { createObjectURL: created, revokeObjectURL: revoked });
    let downloaded = "";
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloaded = this.download;
    });
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    await user.click(
      await screen.findByRole("button", { name: "Download ATS-checked PDF" }, WAIT),
    );
    await waitFor(() => expect(revoked).toHaveBeenCalledWith("blob:fake"), WAIT);
    expect(downloaded).toBe("tailored.pdf");
  });

  it("tells the user when the PDF could not be downloaded", async () => {
    server.use(
      http.get("*/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("*/api/resumes/r1/jobs/job-1/tailoring", () =>
        HttpResponse.json(TAILORED),
      ),
      http.get("*/api/resumes/t9/file", () =>
        HttpResponse.json({ detail: "File is gone" }, { status: 404 }),
      ),
    );
    const user = await mount();
    await user.selectOptions(await screen.findByRole("combobox", {}, WAIT), "r1");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    await user.click(
      await screen.findByRole("button", { name: "Download ATS-checked PDF" }, WAIT),
    );
    expect(await screen.findByRole("alert", {}, WAIT)).toBeInTheDocument();
  });
});

describe("resumeCoachApi error handling", () => {
  it("turns a non-JSON failure into a readable problem", async () => {
    server.use(
      http.post(
        "*/api/resumes/r1/jobs/j/rating",
        () =>
          new HttpResponse("upstream down", { status: 502, statusText: "Bad Gateway" }),
      ),
    );
    await expect(resumeCoachApi.rate("r1", "j")).rejects.toMatchObject({
      message: expect.stringContaining("Bad Gateway") as string,
    });
  });
});
