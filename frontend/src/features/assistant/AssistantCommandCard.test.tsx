import { describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { SETTINGS } from "@/test/handlers";
import { renderInRouter } from "@/test/render";
import type { SettingsResponse } from "@/lib/api";

import { AssistantCommandCard } from "./AssistantCommandCard";
import type { AssistantCommand } from "./conversations";

const settings = {
  ...SETTINGS,
  included_roles: ["ML Engineer"],
  salary_floors: { monthly: 1600 },
  role_aliases: { ml: ["machine learning"] },
} as unknown as SettingsResponse;

function job(id: string, title: string, url = "https://boards.example.test/j/" + id) {
  return {
    id,
    title,
    company: "Example Labs",
    location: ["Cairo, Egypt"],
    url,
    apply_url: null,
  };
}

function command(overrides: Partial<AssistantCommand>): AssistantCommand {
  return {
    action: "navigate",
    page: null,
    target_query: null,
    instructions: null,
    ...overrides,
  };
}

async function mount(cmd: AssistantCommand, result?: string) {
  const onComplete = vi.fn();
  const onNavigate = vi.fn();
  const onOpenJob = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  await renderInRouter(
    <QueryClientProvider client={client}>
      <AssistantCommandCard
        command={cmd}
        result={result}
        searchSettings={settings}
        onComplete={onComplete}
        onNavigate={onNavigate}
        onOpenJob={onOpenJob}
      />
    </QueryClientProvider>,
  );
  return { onComplete, onNavigate, onOpenJob, user: userEvent.setup() };
}

function jobsHandler(items: unknown[]) {
  server.use(
    http.get("*/api/jobs", () => HttpResponse.json({ items, total: items.length })),
  );
}

describe("AssistantCommandCard", () => {
  it("navigates to the named page and reports it", async () => {
    const { user, onNavigate, onComplete } = await mount(
      command({ action: "navigate", page: "answer-bank" }),
    );
    expect(screen.getByText("Open Answer bank")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open page" }));
    expect(onNavigate).toHaveBeenCalledWith("answer-bank");
    expect(onComplete).toHaveBeenCalledWith("Opening Answer bank.");
  });

  it("refuses a navigation with no destination", async () => {
    const { user, onComplete } = await mount(command({ action: "navigate" }));
    expect(screen.getByRole("heading", { name: "Open page" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open page" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The destination page was not specified.",
    );
    expect(onComplete).not.toHaveBeenCalled();
  });

  it("shows the saved filters and starts discovery only after they are confirmed", async () => {
    let body: { idempotency_key?: string } = {};
    server.use(
      http.post("*/api/search", async ({ request }) => {
        body = (await request.json()) as typeof body;
        return HttpResponse.json({ replayed: false });
      }),
    );
    const { user, onComplete } = await mount(command({ action: "start_discovery" }));
    expect(screen.getByText("Roles:")).toBeInTheDocument();
    expect(screen.getByText("ML Engineer")).toBeInTheDocument();
    expect(screen.getByText("monthly 1600")).toBeInTheDocument();
    expect(screen.getByText("machine learning")).toBeInTheDocument();
    const start = screen.getByRole("button", { name: "Start discovery" });
    expect(start).toBeDisabled();
    await user.click(screen.getByRole("checkbox"));
    expect(start).toBeEnabled();
    await user.click(start);
    expect(onComplete).toHaveBeenCalledWith(
      "Discovery started with your saved filters. New matches will appear on Jobs.",
    );
    expect(body.idempotency_key).toMatch(/^assistant:/);
  });

  it("says when a discovery run is already in progress", async () => {
    server.use(http.post("*/api/search", () => HttpResponse.json({ replayed: true })));
    const { user, onComplete } = await mount(command({ action: "start_discovery" }));
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Start discovery" }));
    expect(onComplete).toHaveBeenCalledWith(
      "A discovery run using your saved filters is already in progress.",
    );
  });

  it("opens exactly the posting the user selected", async () => {
    jobsHandler([job("j1", "ML Engineer"), job("j2", "Data Engineer")]);
    const { user, onOpenJob, onComplete } = await mount(
      command({ action: "open_job", target_query: "engineer" }),
    );
    const open = screen.getByRole("button", { name: "Open job details" });
    expect(open).toBeDisabled();
    await user.click(await screen.findByRole("button", { name: /Data Engineer/ }));
    expect(screen.getByRole("button", { name: /Data Engineer/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(open);
    expect(onOpenJob).toHaveBeenCalledWith("j2");
    expect(onComplete).toHaveBeenCalledWith("Opening Data Engineer at Example Labs.");
  });

  it("says so when no saved job matches", async () => {
    jobsHandler([]);
    await mount(command({ action: "shortlist_job", target_query: "nothing" }));
    expect(
      await screen.findByText(/No matching saved jobs were found/),
    ).toBeInTheDocument();
  });

  it("shows the server's reason when the job lookup fails", async () => {
    server.use(
      http.get("*/api/jobs", () =>
        HttpResponse.json({ detail: "jobs are unavailable" }, { status: 500 }),
      ),
    );
    await mount(command({ action: "shortlist_job", target_query: "x" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("shortlists the selected job", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    const calls: string[] = [];
    server.use(
      http.post("*/api/jobs/:id/shortlist", ({ params }) => {
        calls.push(String(params.id));
        return HttpResponse.json({ job_id: params.id, status: "SHORTLISTED" });
      }),
    );
    const { user, onComplete } = await mount(
      command({ action: "shortlist_job", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Add to shortlist" }));
    expect(onComplete).toHaveBeenCalledWith(
      "Added ML Engineer at Example Labs to your shortlist.",
    );
    expect(calls).toEqual(["j1"]);
  });

  it("marks not interested without sending a model-written reason", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    let sentBody = "unset";
    server.use(
      http.post("*/api/jobs/:id/not-interested", async ({ request, params }) => {
        sentBody = await request.text();
        return HttpResponse.json({ job_id: params.id, status: "NOT_INTERESTED" });
      }),
    );
    const { user, onComplete } = await mount(
      command({
        action: "mark_not_interested",
        target_query: "ml",
        instructions: "too far",
      }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Mark not interested" }));
    expect(onComplete).toHaveBeenCalledWith(
      "Marked ML Engineer at Example Labs as not interested.",
    );
    expect(sentBody).toBe("");
  });

  it("prepares a draft application and links to its review", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    let sent: Record<string, unknown> = {};
    server.use(
      http.post("*/api/applications/prepare", async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ application_id: "app_1" });
      }),
    );
    const { user, onComplete } = await mount(
      command({ action: "prepare_application", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Prepare draft" }));
    expect(sent).toMatchObject({ mode: "PREPARE_ONLY", job_id: "j1" });
    expect(onComplete).toHaveBeenCalledWith(
      "Prepared an application for ML Engineer at Example Labs. Review its plan before continuing.",
      { label: "Review application", href: "/applications/app_1/review" },
    );
  });

  it("offers no link when the application id is not a safe path segment", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(
      http.post("*/api/applications/prepare", () =>
        HttpResponse.json({ application_id: "../evil" }),
      ),
    );
    const { user, onComplete } = await mount(
      command({ action: "prepare_application", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Prepare draft" }));
    expect(onComplete).toHaveBeenCalledWith(expect.any(String), undefined);
  });

  it("fills an application to review and never submits it", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(
      http.post("*/api/applications/prepare", () =>
        HttpResponse.json({ application_id: "app_2" }),
      ),
      http.post("*/api/applications/app_2/start", () =>
        HttpResponse.json({ pause: null }),
      ),
    );
    const { user, onComplete } = await mount(
      command({ action: "auto_fill_application", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Fill to review" }));
    expect(onComplete).toHaveBeenCalledWith(
      "The application for ML Engineer is ready for your review. It has not been submitted.",
      { label: "Review application", href: "/applications/app_2/review" },
    );
  });

  it("sends the user to the browser when the application needs input", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(
      http.post("*/api/applications/prepare", () =>
        HttpResponse.json({ application_id: "app_3" }),
      ),
      http.post("*/api/applications/app_3/start", () =>
        HttpResponse.json({ pause: { reason: "captcha" } }),
      ),
    );
    const { user, onComplete } = await mount(
      command({ action: "auto_fill_application", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Fill to review" }));
    expect(onComplete).toHaveBeenCalledWith(
      "The application for ML Engineer needs your input in the browser. It has not been submitted.",
      { label: "Continue in browser", href: "/applications/app_3/browser" },
    );
  });

  it("blocks automatic filling for a LinkedIn posting", async () => {
    jobsHandler([job("j1", "ML Engineer", "https://www.linkedin.com/jobs/view/1")]);
    const { user } = await mount(
      command({ action: "auto_fill_application", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    expect(screen.getByRole("status")).toHaveTextContent(
      "Browser automation is blocked for LinkedIn",
    );
    expect(screen.getByRole("button", { name: "Fill to review" })).toBeDisabled();
  });

  it("rates a CV against the job, offering only readable original CVs", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(
      http.get("*/api/resumes", () =>
        HttpResponse.json([
          {
            id: "r1",
            label: "",
            kind: "original",
            filename: "cv.pdf",
            is_scanned: false,
          },
          {
            id: "r2",
            label: "Scan",
            kind: "original",
            filename: "s.pdf",
            is_scanned: true,
          },
          {
            id: "r3",
            label: "Tailored",
            kind: "tailored",
            filename: "t.pdf",
            is_scanned: false,
          },
        ]),
      ),
      http.post("*/api/resumes/r1/jobs/j1/rating", () =>
        HttpResponse.json({
          job_title: "ML Engineer",
          company: "Example Labs",
          score: 71,
          required_coverage: 66.6,
          summary: "Solid.",
        }),
      ),
    );
    const { user, onComplete } = await mount(
      command({ action: "rate_resume", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    expect(await screen.findByRole("option", { name: "cv.pdf" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Scan" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Tailored" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox"), "r1");
    await user.click(screen.getByRole("button", { name: "Rate CV fit" }));
    expect(onComplete).toHaveBeenCalledWith(
      "ML Engineer at Example Labs: CV fit score 71/100. Required coverage: 67%. Solid.",
    );
  });

  it("says when no original CV exists", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(http.get("*/api/resumes", () => HttpResponse.json([])));
    await mount(command({ action: "rate_resume", target_query: "ml" }));
    expect(
      await screen.findByText(/No readable original CV is available/),
    ).toBeInTheDocument();
  });

  it("tailors a CV with the user's direction and links to resumes", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    let sent: { instructions?: string } = {};
    server.use(
      http.get("*/api/resumes", () =>
        HttpResponse.json([
          {
            id: "r1",
            label: "Main CV",
            kind: "original",
            filename: "cv.pdf",
            is_scanned: false,
          },
        ]),
      ),
      http.post("*/api/resumes/r1/jobs/j1/tailoring", async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return HttpResponse.json({
          label: "Tailored for Example",
          rationale: "Because.",
        });
      }),
    );
    const { user, onComplete } = await mount(
      command({
        action: "tailor_resume",
        target_query: "ml",
        instructions: "Lead with ML",
      }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.selectOptions(await screen.findByRole("combobox"), "r1");
    expect(screen.getByRole("textbox")).toHaveValue("Lead with ML");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    expect(sent.instructions).toBe("Lead with ML");
    expect(onComplete).toHaveBeenCalledWith(
      expect.stringContaining("Created Tailored for Example."),
      { label: "Open resumes", href: "/resumes" },
    );
  });

  it("falls back to a no-new-facts direction when the tailoring text is blank", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    let sent: { instructions?: string } = {};
    server.use(
      http.get("*/api/resumes", () =>
        HttpResponse.json([
          {
            id: "r1",
            label: "Main CV",
            kind: "original",
            filename: "cv.pdf",
            is_scanned: false,
          },
        ]),
      ),
      http.post("*/api/resumes/r1/jobs/j1/tailoring", async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return HttpResponse.json({ label: "T", rationale: "R" });
      }),
    );
    const { user } = await mount(
      command({ action: "tailor_resume", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.selectOptions(await screen.findByRole("combobox"), "r1");
    await user.click(screen.getByRole("button", { name: "Create tailored CV" }));
    await vi.waitFor(() => expect(sent.instructions).toBeDefined());
    expect(sent.instructions).toBe(
      "Emphasize the strongest evidence for this job without adding facts.",
    );
  });

  it("shows the failure and lets the user retry when an action is refused", async () => {
    jobsHandler([job("j1", "ML Engineer")]);
    server.use(
      http.post("*/api/jobs/:id/shortlist", () =>
        HttpResponse.json({ detail: "Shortlist is full" }, { status: 409 }),
      ),
    );
    const { user, onComplete } = await mount(
      command({ action: "shortlist_job", target_query: "ml" }),
    );
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }));
    await user.click(screen.getByRole("button", { name: "Add to shortlist" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(onComplete).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Add to shortlist" })).toBeEnabled();
  });

  it("shows the result and its link instead of the action button once completed", async () => {
    await mount(command({ action: "shortlist_job", target_query: "ml" }), "All done.");
    expect(screen.getByText("Completed")).toBeInTheDocument();
    expect(screen.getByText("All done.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
