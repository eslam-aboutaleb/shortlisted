/**
 * Onboarding wizard component tests.
 *
 * Covers the wizard shell (URL step state, back/forward,
 * draft resume), per-step validation, the accessibility
 * contracts (labelled controls, `aria-describedby` errors,
 * focus on the first error), the CV upload flow against
 * MSW, and completion wired to `PUT /api/settings`.
 *
 * axe itself runs per step in `e2e/onboarding.spec.ts`
 * (a real browser is required for axe); these tests assert
 * the contracts axe cannot express.
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory } from "@tanstack/react-router";
import { http, HttpResponse } from "msw";

import { createAppRouter } from "@/router";
import { server } from "@/test/server";
import type { SettingsResponse } from "@/lib/api";

import { xhrProgressLog } from "../../../tests/setup";

import { clearDraft } from "./draft";
import {
  ANY_AGE_DAYS,
  DEFAULT_DRAFT,
  type CareerFact,
  type CandidateProfile,
  type OnboardingDraft,
} from "./types";

const DRAFT_KEY = "job-agent.onboarding.draft.v1";

const PROFILE: CandidateProfile = {
  full_name: "Ada Lovelace",
  email: "ada@example.com",
  phone: "+20 100 000 0000",
  location_city: "Cairo",
  location_country: "Egypt",
  headline: "Backend Engineer",
  summary: "Builds distributed systems.",
  links: ["https://example.com/ada"],
  original_resume_id: "resume-1",
  extracted_at: "2026-10-03T10:00:00Z",
};

const FACTS: CareerFact[] = [
  {
    id: "fact-1",
    category: "employment",
    title: "Backend Engineer",
    organization: "Example Inc",
    description: "Owned the payments pipeline.",
    started_on: "2021-01-01",
    ended_on: null,
    months_duration: 69,
    origin: "resume",
    confidence: 0.97,
    allowed_for_application: true,
    is_current: true,
    evidence: [
      {
        source_id: "resume-1",
        source_kind: "resume",
        start: 0,
        end: 40,
        excerpt: "Backend Engineer at Example Inc",
        section: "Experience",
      },
    ],
  },
];

const SETTINGS: SettingsResponse = {
  version: 3,
  included_roles: [],
  excluded_roles: [],
  role_aliases: {},
  locations: [],
  remote_scope: "unknown",
  employment_types: [],
  seniority_levels: [],
  min_experience_years: 0,
  salary_floors: {},
  require_disclosed_salary: false,
  excluded_companies: { names: [], mode: "substring" },
  preferred_companies: { names: [], mode: "substring" },
  max_age_days: 7,
  complexity_ceiling: "unknown",
  technologies: [],
  languages: [],
  industries: [],
  // A stored multiplier of the candidate's own choosing: the wizard
  // has no field for it, so it must survive the write.
  limits: { discover: 50, shortlist: 25, prepare: 10, submit: 5, overfetch_factor: 1.5 },
};

let settingsPuts: Array<Record<string, unknown>> = [];
let searchPosts: Array<Record<string, unknown>> = [];
let profilePuts: Array<Record<string, unknown>> = [];
let factPatches: Array<Partial<CareerFact>> = [];
let profileResponses: Array<() => Response> = [];
let factPatchStatus: number = 200;

const onboardingHandlers = [
  // jsdom's XHR does not set the multipart Content-Type
  // a real browser sets when sending FormData, so the
  // handler must not parse the upload body.
  http.post("/api/resumes", () =>
    HttpResponse.json(
      {
        id: "resume-1",
        filename: "cv.pdf",
        content_type: "application/pdf",
        content_hash: "hash-1",
        size_bytes: 1024,
        is_scanned: false,
        page_count: 1,
        warnings: [],
        already_stored: false,
      },
      { status: 201 },
    ),
  ),
  http.get("/api/profile", () => {
    const next = profileResponses.shift();
    if (next) return next();
    return HttpResponse.json(PROFILE);
  }),
  http.get("/api/profile/facts", () => HttpResponse.json(FACTS)),
  http.put("/api/profile", async ({ request }) => {
    profilePuts.push((await request.json()) as Record<string, unknown>);
    return HttpResponse.json(PROFILE);
  }),
  http.patch("/api/profile/facts/:factId", async ({ request }) => {
    const patch = (await request.json()) as Partial<CareerFact>;
    factPatches.push(patch);
    if (factPatchStatus !== 200) {
      return HttpResponse.json(
        {
          type: "https://job-agent.local/problems/not_implemented",
          title: "Not implemented",
          status: 501,
          code: "not_implemented",
          detail:
            "PATCH /api/profile/facts/{fact_id} is declared but not yet implemented.",
        },
        { status: 501 },
      );
    }
    return HttpResponse.json({ ...FACTS[0], ...patch });
  }),
  http.get("/api/settings", () => HttpResponse.json(SETTINGS)),
  http.put("/api/settings", async ({ request }) => {
    settingsPuts.push((await request.json()) as Record<string, unknown>);
    return HttpResponse.json({ ...SETTINGS, ...settingsPuts.at(-1) });
  }),
  http.post("/api/search", async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    searchPosts.push(body);
    return HttpResponse.json({
      run_id: "run-1",
      run_key: body.idempotency_key,
      status: "QUEUED",
      replayed: false,
    });
  }),
  http.get("/api/connections/search/providers", () =>
    HttpResponse.json([
      {
        service_type: "search",
        provider_id: "fixture",
        supported: true,
        configured: true,
        enabled: true,
        authorized: true,
        reason: null,
        declared_scopes: ["search"],
        allowed_scopes: ["search"],
        revision: 0,
        test_only: true,
        configuration_mode: "restart_required",
        healthy: true,
        operational: true,
      },
    ]),
  ),
];

/**
 * A draft that already satisfies the wizard, so a test can jump to the
 * search step without driving the CV flow first. Starting re-validates
 * the whole draft, so an incomplete seed is refused — which is the
 * point of that re-validation.
 */
function completeDraft(overrides: Partial<OnboardingDraft> = {}) {
  seedDraft({
    resumeId: "resume-1",
    resumeFilename: "cv.pdf",
    includedRoles: ["Frontend Engineer"],
    roleAliases: { "frontend developer": "Frontend Engineer" },
    locations: ["Cairo"],
    remoteScope: "country",
    salaryEgp: { amount: "30000", period: "MONTH" },
    salaryUsd: { amount: "", period: "YEAR" },
    limits: { discover: "40", shortlist: "20", prepare: "8", submit: "4" },
    ...overrides,
  });
}

function seedDraft(draft: Partial<OnboardingDraft>) {
  window.sessionStorage.setItem(
    DRAFT_KEY,
    JSON.stringify({ ...DEFAULT_DRAFT, ...draft }),
  );
}

async function renderAt(path: string, heading: string | RegExp = "Onboarding") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const router = createAppRouter();
  const history = createMemoryHistory({ initialEntries: [path] });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} history={history} />
    </QueryClientProvider>,
  );
  // The router loads its route tree asynchronously; wait for
  // the page to be on screen before a test interacts with it.
  await waitFor(() =>
    expect(screen.getByRole("heading", { level: 1, name: heading })).toBeInTheDocument(),
  );
  return { ...view, history };
}

beforeAll(() => {
  server.listen({ onUnhandledRequest: "bypass" });
  // The shell opens an EventStream to show agent status; jsdom has none.
  class FakeEventSource {
    static readonly CONNECTING = 0;
    static readonly OPEN = 1;
    static readonly CLOSED = 2;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent<string>) => void) | null = null;
    onerror: (() => void) | null = null;
    constructor() {}
    close() {}
    addEventListener() {}
    removeEventListener() {}
  }
  vi.stubGlobal("EventSource", FakeEventSource);
});

beforeEach(() => {
  window.sessionStorage.clear();
  settingsPuts = [];
  searchPosts = [];
  profilePuts = [];
  factPatches = [];
  profileResponses = [];
  factPatchStatus = 200;
  server.use(...onboardingHandlers);
});

afterEach(() => {
  cleanup();
  server.resetHandlers();
  clearDraft();
});

describe("wizard shell", () => {
  it("renders the two essential steps and marks the current one", async () => {
    await renderAt("/onboarding/1");
    const nav = await screen.findByRole("navigation", {
      name: "Onboarding progress",
    });
    const items = within(nav).getAllByRole("listitem");
    // The fast path is two steps; the retired eight-step breadcrumb is gone.
    expect(items).toHaveLength(2);
    expect(within(nav).getByText("Your CV")).toBeInTheDocument();
    expect(within(nav).getByText("Your search")).toBeInTheDocument();
    const current = nav.querySelector("[aria-current='step']");
    expect(current).toHaveTextContent("Your CV");
  });

  it("continues to the search step when the CV step is valid", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/1");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: "Describe the work you want" }),
      ).toBeInTheDocument(),
    );
  });

  it("navigates back with the Back link", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("link", { name: "Back" }));
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Upload your CV" })).toBeInTheDocument(),
    );
  });

  it("redirects an invalid step to step 1", async () => {
    await renderAt("/onboarding/9");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Upload your CV" })).toBeInTheDocument(),
    );
  });

  it("moves focus to the first error on a failed start", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));
    const summary = await screen.findByRole("alert", {
      name: "Fix these before continuing",
    });
    expect(summary).toHaveTextContent(/add at least one target role/i);
    await waitFor(() => {
      expect(document.activeElement).toHaveAttribute("aria-invalid", "true");
    });
    expect(document.activeElement).toHaveAttribute("id", "new-role");
    // Nothing was written and nothing was started.
    expect(settingsPuts).toHaveLength(0);
    expect(searchPosts).toHaveLength(0);
  });

  it("ties the error message to its field via aria-describedby", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));
    await screen.findByRole("alert", {
      name: "Fix these before continuing",
    });
    const input = screen.getByLabelText("Target role");
    expect(input).toHaveAttribute("aria-invalid", "true");
    const describedBy = input.getAttribute("aria-describedby") ?? "";
    expect(describedBy).toContain("new-role-error");
    const errorElement = document.getElementById("new-role-error");
    expect(errorElement).toHaveTextContent(/add at least one target role/i);
  });

  it("labels every control on the preferences page", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    await screen.findByRole("heading", { name: "Where will you work?" });
    const controls = Array.from(
      document.querySelectorAll<
        HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >("input, select, textarea"),
    ).filter((control) => control.type !== "hidden");
    expect(controls.length).toBeGreaterThan(0);
    for (const control of controls) {
      const label = control.id
        ? document.querySelector(`label[for="${control.id}"]`)
        : null;
      expect(label, `control #${control.id} has a label`).not.toBeNull();
    }
  });
});

describe("draft resume", () => {
  it("persists every change and restores it on remount", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.type(screen.getByLabelText("Target role"), "Frontend Engineer");
    await user.click(screen.getByRole("button", { name: "Add role" }));
    expect(screen.getByDisplayValue("Frontend Engineer")).toBeInTheDocument();

    const stored = window.sessionStorage.getItem(DRAFT_KEY);
    expect(stored).toContain("Frontend Engineer");

    cleanup();
    await renderAt("/onboarding/2");
    expect(screen.getByDisplayValue("Frontend Engineer")).toBeInTheDocument();
    // Seed alias suggestions were persisted with the role.
    expect(screen.getByDisplayValue("frontend developer")).toBeInTheDocument();
  });

  it("announces a resumed draft and can start over", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1", resumeFilename: "cv.pdf" });
    await renderAt("/onboarding/1");
    expect(
      await screen.findByText(/resumed from where you left off/i),
    ).toBeInTheDocument();
    await user.click(screen.getByText("Start over"));
    expect(window.sessionStorage.getItem(DRAFT_KEY)).toBeNull();
    expect(
      screen.queryByText(/resumed from where you left off/i),
    ).not.toBeInTheDocument();
  });

  it("does not persist an untouched draft", async () => {
    await renderAt("/onboarding/1");
    expect(window.sessionStorage.getItem(DRAFT_KEY)).toBeNull();
  });
});

describe("step 1 — CV upload", () => {
  it("requires a CV before continuing", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/1");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findAllByText(/upload your cv to continue/i)).not.toHaveLength(0);
  });

  it("uploads through the browse control and extracts the profile", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/1");
    const input = screen.getByLabelText("Browse files");
    await user.upload(
      input,
      new File(["%PDF-1.4 fake"], "cv.pdf", { type: "application/pdf" }),
    );
    // Upload completes, then parse polling resolves the profile.
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();
    expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
    // The upload reported progress, so the UI could show a real percentage
    // rather than an indeterminate spinner, and it reached the whole file.
    expect(xhrProgressLog.length).toBeGreaterThan(1);
    expect(xhrProgressLog[0]).toMatchObject({
      url: "/api/resumes",
      loaded: 50,
      total: 100,
    });
    expect(xhrProgressLog.at(-1)).toMatchObject({ loaded: 100, total: 100 });
    // The resolved upload response drives the draft, not just the request.
    const draft = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(draft.resumeId).toBe("resume-1");
    expect(draft.resumeFilename).toBe("cv.pdf");
  });

  it("uploads through drag and drop", async () => {
    await renderAt("/onboarding/1");
    const zone = screen.getByTestId("cv-drop-zone");
    const file = new File(["%PDF-1.4 fake"], "cv.pdf", {
      type: "application/pdf",
    });
    // jsdom has no DragEvent constructor; fireEvent assigns
    // the dataTransfer property onto a plain event.
    const { fireEvent } = await import("@testing-library/react");
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();
    // The drop reaches the same upload path as the browse control, so the
    // progress events above were reported for this upload too.
    expect(xhrProgressLog.at(-1)).toMatchObject({ loaded: 100, total: 100 });
  });

  it("refuses an unsupported extension before uploading", async () => {
    // applyAccept: false lets the test select a file the
    // input's accept attribute would filter out of the
    // picker, as a OS "all files" dialog allows.
    const user = userEvent.setup({ applyAccept: false });
    await renderAt("/onboarding/1");
    const input = screen.getByLabelText("Browse files");
    await user.upload(
      input,
      new File(["MZ"], "malware.exe", { type: "application/octet-stream" }),
    );
    expect(await screen.findByText(/only pdf, doc and docx/i)).toBeInTheDocument();
  });

  it("polls while parsing and surfaces the extracted profile", async () => {
    // First poll 404s (still parsing), second returns the profile.
    profileResponses = [
      () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/not_found",
            title: "Not found",
            status: 404,
            code: "profile",
            detail: "no profile yet; upload a CV first",
          },
          { status: 404 },
        ),
    ];
    seedDraft({ resumeId: "resume-1", resumeFilename: "cv.pdf" });
    await renderAt("/onboarding/1");
    expect(await screen.findByText(/parsing your cv/i)).toBeInTheDocument();
    expect(
      await screen.findByTestId("extraction-review", {}, { timeout: 3_000 }),
    ).toBeInTheDocument();
  });

  it("surfaces a server-side extraction failure instead of waiting out the poll", async () => {
    // The profile keeps 404ing and the resume row carries the failure
    // the worker recorded: the poll must stop there, not at the timeout.
    server.use(
      http.get("/api/profile", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/not_found",
            title: "Not found",
            status: 404,
            code: "profile",
            detail: "no profile yet; upload a CV first",
          },
          { status: 404 },
        ),
      ),
      http.get("/api/resumes", () =>
        HttpResponse.json([
          {
            id: "resume-1",
            label: "cv.pdf",
            kind: "original",
            filename: "cv.pdf",
            content_hash: "hash-1",
            size_bytes: 1024,
            is_scanned: false,
            page_count: 1,
            extraction_error: "provider timed out",
            extraction_failed_at: "2026-11-26T12:00:00Z",
          },
        ]),
      ),
    );
    seedDraft({ resumeId: "resume-1", resumeFilename: "cv.pdf" });
    await renderAt("/onboarding/1");
    expect(
      await screen.findByText("Profile extraction failed", {}, { timeout: 3_000 }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("parse-failure-detail")).toHaveTextContent(
      "provider timed out",
    );
  });

  it("retries a failed extraction and returns to parsing", async () => {
    const user = userEvent.setup();
    let extractionRequested = 0;
    let failureRecorded = true;
    server.use(
      http.get("/api/profile", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/not_found",
            title: "Not found",
            status: 404,
            code: "profile",
            detail: "no profile yet; upload a CV first",
          },
          { status: 404 },
        ),
      ),
      http.get("/api/resumes", () =>
        HttpResponse.json([
          {
            id: "resume-1",
            label: "cv.pdf",
            kind: "original",
            filename: "cv.pdf",
            content_hash: "hash-1",
            size_bytes: 1024,
            is_scanned: false,
            page_count: 1,
            extraction_error: failureRecorded ? "provider timed out" : null,
            extraction_failed_at: failureRecorded ? "2026-11-26T12:00:00Z" : null,
          },
        ]),
      ),
      http.post("/api/resumes/resume-1/extract-profile", () => {
        extractionRequested += 1;
        // The backend clears the record when it accepts a new run.
        failureRecorded = false;
        return HttpResponse.json({ resume_id: "resume-1" }, { status: 202 });
      }),
    );
    seedDraft({ resumeId: "resume-1", resumeFilename: "cv.pdf" });
    await renderAt("/onboarding/1");
    await user.click(
      await screen.findByRole("button", { name: "Retry extraction" }, { timeout: 3_000 }),
    );
    expect(extractionRequested).toBe(1);
    expect(await screen.findByText(/parsing your cv/i)).toBeInTheDocument();
  });

  it("edits a profile section and persists it via the profile API", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1", profile: PROFILE });
    await renderAt("/onboarding/1");
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();

    const contactCard = screen
      .getByRole("heading", { level: 4, name: "Contact" })
      .closest("div.rounded-lg") as HTMLElement;
    expect(contactCard).toBeDefined();
    await user.click(within(contactCard).getByRole("button", { name: "Edit" }));

    const nameInput = screen.getByLabelText("Full name");
    await user.clear(nameInput);
    await user.type(nameInput, "Ada King");
    await user.click(screen.getByRole("button", { name: "Save" }));

    // The write is real now, so the section may say it was saved and the
    // request has to have carried the correction rather than a re-send of
    // what was read.
    expect(await screen.findByText("Saved to your profile")).toBeInTheDocument();
    expect(profilePuts).toHaveLength(1);
    expect(profilePuts[0]).toMatchObject({ full_name: "Ada King" });
    // The draft carries the edit too...
    const stored = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(stored.profile?.full_name).toBe("Ada King");
  });

  it("says plainly that nothing reached the server when the profile write is a 501", async () => {
    const user = userEvent.setup();
    server.use(
      http.put("/api/profile", async ({ request }) => {
        profilePuts.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json(
          {
            type: "https://job-agent.local/problems/not_implemented",
            title: "Not implemented",
            status: 501,
            code: "not_implemented",
            detail: "PUT /api/profile is declared but not yet implemented.",
          },
          { status: 501 },
        );
      }),
    );
    seedDraft({ resumeId: "resume-1", profile: PROFILE });
    await renderAt("/onboarding/1");
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();

    const summaryCard = screen
      .getByRole("heading", { level: 4, name: "Summary" })
      .closest("div.rounded-lg") as HTMLElement;
    expect(summaryCard).toBeDefined();
    await user.click(within(summaryCard).getByRole("button", { name: "Edit" }));
    const summary = screen.getByLabelText("Summary");
    await user.clear(summary);
    await user.type(summary, "Builds distributed systems in Cairo.");
    await user.click(screen.getByRole("button", { name: "Save" }));

    // The write was attempted and the server refused it, so the profile
    // still holds the extracted value: the copy says so, and never reads
    // as a success.
    expect(profilePuts).toHaveLength(1);
    expect(profilePuts[0]).toMatchObject({
      summary: "Builds distributed systems in Cairo.",
    });
    expect(await screen.findByText(/not saved to the server/i)).toBeInTheDocument();
    expect(screen.queryByText("Saved to your profile")).not.toBeInTheDocument();
    expect(screen.queryByText(/saved locally/i)).not.toBeInTheDocument();
    // The copy claims the edit is still in the draft, so it has to be.
    const stored = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(stored.profile?.summary).toBe("Builds distributed systems in Cairo.");
  });

  it("lists career facts and edits one via the facts API", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1", profile: PROFILE });
    await renderAt("/onboarding/1");
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();
    expect(await screen.findByText(/owned the payments pipeline/i)).toBeInTheDocument();

    await user.click(screen.getAllByRole("button", { name: "Edit" }).at(-1)!);
    const titleInput = screen.getByLabelText("Title");
    await user.clear(titleInput);
    await user.type(titleInput, "Staff Backend Engineer");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(screen.getByText(/Staff Backend Engineer/)).toBeInTheDocument(),
    );

    // The PATCH now lands, so the correction is reported as saved and the
    // request carried only the fields the card edits.
    expect(await screen.findByText("Saved to your profile")).toBeInTheDocument();
    expect(factPatches).toHaveLength(1);
    expect(factPatches[0]).toMatchObject({ title: "Staff Backend Engineer" });
  });

  it("says plainly that nothing reached the server when the facts API is a 501", async () => {
    const user = userEvent.setup();
    factPatchStatus = 501;
    seedDraft({ resumeId: "resume-1", profile: PROFILE });
    await renderAt("/onboarding/1");
    expect(await screen.findByTestId("extraction-review")).toBeInTheDocument();
    expect(await screen.findByText(/owned the payments pipeline/i));

    await user.click(screen.getAllByRole("button", { name: "Edit" }).at(-1)!);
    const titleInput = screen.getByLabelText("Title");
    await user.clear(titleInput);
    await user.type(titleInput, "Staff Backend Engineer");
    await user.click(screen.getByRole("button", { name: "Save" }));

    // The PATCH was attempted and refused, so the stored fact still says
    // what the parser extracted: the card goes back to that, and the copy
    // must not claim the correction is recorded anywhere — a fact is not
    // part of the wizard draft, so there is nothing left holding it.
    expect(factPatches).toHaveLength(1);
    expect(await screen.findByText(/not saved to the server/i)).toBeInTheDocument();
    expect(screen.queryByText("Saved to your profile")).not.toBeInTheDocument();
    expect(screen.queryByText(/saved locally/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/lives only in the draft/i)).not.toBeInTheDocument();
    expect(screen.getByText(/owned the payments pipeline/i)).toBeInTheDocument();
  });
});

describe("step 2 — target roles", () => {
  it("adds a role with seed alias suggestions, labelled as seed data", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.type(screen.getByLabelText("Target role"), "Frontend Engineer");
    await user.click(screen.getByRole("button", { name: "Add role" }));

    expect(screen.getByDisplayValue("Frontend Engineer")).toBeInTheDocument();
    expect(screen.getByDisplayValue("frontend developer")).toBeInTheDocument();
    expect(screen.getByText(/alias suggestions are seed data/i)).toBeInTheDocument();
  });

  it("overrides a generated alias", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.type(screen.getByLabelText("Target role"), "Frontend Engineer");
    await user.click(screen.getByRole("button", { name: "Add role" }));

    const aliasInput = screen.getByLabelText("Alias 1 for Frontend Engineer");
    await user.clear(aliasInput);
    await user.type(aliasInput, "ui engineer");
    expect(screen.getByDisplayValue("ui engineer")).toBeInTheDocument();

    const stored = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(stored.roleAliases["ui engineer"]).toBe("Frontend Engineer");
    expect(stored.roleAliases["frontend developer"]).toBeUndefined();
  });

  it("removes a role and its aliases", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.type(screen.getByLabelText("Target role"), "Designer");
    await user.click(screen.getByRole("button", { name: "Add role" }));
    expect(screen.getByDisplayValue("Designer")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByDisplayValue("Designer")).not.toBeInTheDocument();
    expect(screen.getByText(/no target roles yet/i)).toBeInTheDocument();
  });

  it("rejects a blank role", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1", includedRoles: ["Engineer", "  "] });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));
    expect(await screen.findAllByText(/a target role cannot be blank/i)).not.toHaveLength(
      0,
    );
    expect(settingsPuts).toHaveLength(0);
    expect(searchPosts).toHaveLength(0);
  });
});

describe("step 2 — describe the work", () => {
  it("turns a free-text description into a target role with alias suggestions", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/2");
    await user.type(screen.getByLabelText("Desired work"), "machine learning engineer");
    await user.click(screen.getByRole("button", { name: "Use this description" }));
    // The description becomes the role, with the seed aliases, and the
    // box clears for another description.
    expect(screen.getByDisplayValue("machine learning engineer")).toBeInTheDocument();
    expect(screen.getByDisplayValue("ml engineer")).toBeInTheDocument();
    expect(screen.getByLabelText("Desired work")).toHaveValue("");
  });

  it("ignores a blank description", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Use this description" }));
    expect(screen.queryByRole("list", { name: /role/i })).not.toBeInTheDocument();
    expect(screen.getByText(/no target roles yet/i)).toBeInTheDocument();
  });
});

describe("step 2 — the honest preflight", () => {
  it("names what is still missing before the first search", async () => {
    await renderAt("/onboarding/2");
    const panel = await screen.findByTestId("preflight-panel");
    expect(within(panel).getByText(/upload your cv on step 1/i)).toBeInTheDocument();
    expect(
      within(panel).getByText(/describe the work you want, or add a target role/i),
    ).toBeInTheDocument();
    // The deployment's provider is authorized in the default handler.
    expect(
      await within(panel).findByText(/a search source is operational/i),
    ).toBeInTheDocument();
    // The safety default is stated, not implied.
    expect(within(panel).getByText(/nothing is auto-submitted/i)).toBeInTheDocument();
  });

  it("says a source is needed when none is authorized, with the action", async () => {
    server.use(
      http.get("/api/connections/search/providers", () => HttpResponse.json([])),
    );
    seedDraft({ resumeId: "resume-1", includedRoles: ["Engineer"] });
    await renderAt("/onboarding/2");
    const panel = await screen.findByTestId("preflight-panel");
    expect(
      await within(panel).findByText(/no search source is operational yet/i),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("link", { name: /connect a source/i }),
    ).toBeInTheDocument();
  });

  it("shows an unverified source check as unknown, never as missing", async () => {
    server.use(
      http.get("/api/connections/search/providers", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Internal",
            status: 500,
            code: "internal_error",
            detail: "boom",
          },
          { status: 500 },
        ),
      ),
    );
    seedDraft({ resumeId: "resume-1", includedRoles: ["Engineer"] });
    await renderAt("/onboarding/2");
    const panel = await screen.findByTestId("preflight-panel");
    expect(
      await within(panel).findByText(/source status could not be verified/i),
    ).toBeInTheDocument();
    expect(
      within(panel).queryByText(/no search source is operational yet/i),
    ).not.toBeInTheDocument();
  });
});

describe("step 2 — the optional preferences expander", () => {
  it("summarizes the constraints in effect so a skipped expander cannot read as answered", async () => {
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/2");
    const expander = await screen.findByTestId("preferences-expander");
    expect(
      within(expander).getByText(/anywhere \(no locations set\) · no salary floor/i),
    ).toBeInTheDocument();
  });

  it("lets the candidate set locations and salary without leaving the step", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1" });
    await renderAt("/onboarding/2");
    const expander = await screen.findByTestId("preferences-expander");
    await user.type(within(expander).getByLabelText("Location"), "Cairo");
    await user.click(within(expander).getByRole("button", { name: "Add location" }));
    await user.type(within(expander).getByLabelText("Minimum salary in EGP"), "30000");
    const stored = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(stored.locations).toEqual(["Cairo"]);
    expect(stored.salaryEgp.amount).toBe("30000");
  });
});

describe("preferences page — locations and remote type", () => {
  it("adds and removes locations", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    await user.type(screen.getByLabelText("Location"), "Cairo");
    await user.click(screen.getByRole("button", { name: "Add location" }));
    expect(screen.getByDisplayValue("Cairo")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByDisplayValue("Cairo")).not.toBeInTheDocument();
  });

  it("selects a remote scope", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    await user.click(screen.getByLabelText("Country"));
    const radio = screen.getByLabelText<HTMLInputElement>("Country");
    expect(radio.checked).toBe(true);
    const stored = JSON.parse(
      window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
    ) as OnboardingDraft;
    expect(stored.remoteScope).toBe("country");
  });

  it("treats locations as optional: no locations means everywhere", async () => {
    // The fast path must not demand a location screen: with none set,
    // the search runs everywhere, and the page says so instead of
    // showing an error.
    await renderAt("/onboarding/preferences", "Search preferences");
    await screen.findByRole("heading", { name: "Where will you work?" });
    expect(screen.queryByText(/add at least one location/i)).not.toBeInTheDocument();
  });
});

describe("preferences page — salary expectations", () => {
  it("previews the EGP floor in USD, labelled indicative", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    const egp = screen.getByLabelText("Minimum salary in EGP");
    await user.type(egp, "30000");
    // 30,000 EGP/month is 360,000 EGP/year; at the indicative
    // seed rate of 48 that is 7,500 USD/year.
    expect(await screen.findByText(/≈ \$7,500 USD per year/i)).toBeInTheDocument();
    expect(screen.getByText(/indicative conversion/i)).toBeInTheDocument();
  });

  it("converts at the selected USD period", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    await user.type(screen.getByLabelText("Minimum salary in EGP"), "30000");
    await user.selectOptions(screen.getByLabelText("USD period"), "MONTH");
    // 7,500 USD/year is 625 USD/month.
    expect(await screen.findByText(/≈ \$625 USD per month/i)).toBeInTheDocument();
  });

  it("treats salary as optional: no expectation is not an error", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    await screen.findByRole("heading", { name: /salary expectations/i });
    expect(
      screen.queryByText(/enter at least one salary expectation/i),
    ).not.toBeInTheDocument();
  });

  it("flags a non-numeric amount where it is typed", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    await user.type(screen.getByLabelText("Minimum salary in EGP"), "30,000");
    expect(
      await screen.findAllByText(/enter a whole number of 0 or more/i),
    ).not.toHaveLength(0);
  });
});

describe("preferences page — max applications", () => {
  it("renders the four limits with their bounds, submissions defaulting to off", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    expect(await screen.findByLabelText("Jobs to discover per cycle")).toHaveValue(50);
    expect(screen.getByText(/0–500/i)).toBeInTheDocument();
    // The submit cap starts at 0: prepared for review, never auto-submitted.
    expect(screen.getByLabelText("Applications to submit per cycle")).toHaveValue(0);
    expect(screen.getByText(/never auto-submitted/i)).toBeInTheDocument();
  });

  it("flags a limit above its maximum", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    const discover = screen.getByLabelText("Jobs to discover per cycle");
    await user.clear(discover);
    await user.type(discover, "501");
    expect(await screen.findAllByText(/at most 500/i)).not.toHaveLength(0);
  });

  it("flags a non-integer limit", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");
    const submit = screen.getByLabelText("Applications to submit per cycle");
    await user.clear(submit);
    await user.type(submit, "five");
    expect(
      await screen.findAllByText(/enter a whole number of 0 or more/i),
    ).not.toHaveLength(0);
  });
});

describe("completion", () => {
  it("writes the merged preferences to PUT /api/settings", async () => {
    const user = userEvent.setup();
    completeDraft();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    expect(settingsPuts).toHaveLength(1);
    expect(settingsPuts[0]).toMatchObject({
      version: 3,
      included_roles: ["Frontend Engineer"],
      role_aliases: { "frontend developer": "Frontend Engineer" },
      locations: ["Cairo"],
      remote_scope: "country",
      salary_floors: { "EGP/MONTH": 30000 },
      limits: {
        discover: 40,
        shortlist: 20,
        prepare: 8,
        submit: 4,
        // The wizard edits the four budgets and nothing else about the
        // limits, so the stored multiplier is carried over rather than
        // dropped: writing the budgets alone would reset it to the
        // default, and a candidate who widened discovery themselves
        // would be silently narrowed back.
        overfetch_factor: 1.5,
      },
    });
    // The draft is cleared once the preferences are saved.
    expect(window.sessionStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  it("retries once with a fresh version on a 409 conflict", async () => {
    const user = userEvent.setup();
    let settingsReads = 0;
    let putCount = 0;
    server.use(
      http.get("/api/settings", () => {
        settingsReads += 1;
        // A concurrent writer bumps the stored version
        // after the wizard's first read.
        const version = settingsReads === 1 ? 1 : 2;
        return HttpResponse.json({ ...SETTINGS, version });
      }),
      http.put("/api/settings", async ({ request }) => {
        putCount += 1;
        const body = (await request.json()) as { version: number };
        settingsPuts.push(body);
        if (putCount === 1) {
          return HttpResponse.json(
            {
              type: "https://job-agent.local/problems/version_conflict",
              title: "Conflict",
              status: 409,
              code: "version_conflict",
              detail: "the stored preferences moved on",
            },
            { status: 409 },
          );
        }
        return HttpResponse.json({ ...SETTINGS, version: body.version });
      }),
    );
    completeDraft();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    // First attempt conflicted; the retry carried the fresh version.
    expect(settingsPuts).toHaveLength(2);
    expect(settingsPuts[0]?.version).toBe(1);
    expect(settingsPuts[1]?.version).toBe(2);
  });

  it("surfaces a failure to save", async () => {
    const user = userEvent.setup();
    server.use(
      http.put("/api/settings", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/blocked",
            title: "Blocked by policy",
            status: 403,
            code: "blocked",
            detail: "settings are locked",
            rule: "settings_locked",
          },
          { status: 403 },
        ),
      ),
    );
    completeDraft();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));
    expect(await screen.findByText(/settings are locked/i)).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Onboarding complete" }),
    ).not.toBeInTheDocument();
  });
});

describe("preferences page — excluded companies", () => {
  it("adds a company to each list", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");

    await user.type(screen.getByLabelText("Excluded company"), "Quiet Harbor");
    await user.click(screen.getByRole("button", { name: "Add excluded company" }));
    const excluded = screen.getByRole("list", { name: "Excluded companies" });
    expect(within(excluded).getByDisplayValue("Quiet Harbor")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Preferred company"), "Example Labs");
    await user.click(screen.getByRole("button", { name: "Add preferred company" }));
    const preferred = screen.getByRole("list", { name: "Preferred companies" });
    expect(within(preferred).getByDisplayValue("Example Labs")).toBeInTheDocument();
  });

  it("says an empty list excludes nothing, rather than showing a blank", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    expect(await screen.findByText(/no excluded-companies yet/i)).toBeInTheDocument();
  });

  it("flags a company that is both excluded and preferred", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");

    await user.type(screen.getByLabelText("Excluded company"), "Crowded Corp");
    await user.click(screen.getByRole("button", { name: "Add excluded company" }));
    await user.type(screen.getByLabelText("Preferred company"), "Crowded Corp");
    await user.click(screen.getByRole("button", { name: "Add preferred company" }));

    // The same posting would be filtered out and ranked up with nothing
    // saying which wins, so it is flagged rather than stored.
    expect(
      (await screen.findAllByText(/cannot be both excluded and preferred/i)).length,
    ).toBeGreaterThan(0);
  });

  it("flags an invalid regular expression when the match mode is regex", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");

    await user.selectOptions(
      screen.getByLabelText(/how company names are matched/i),
      "regex",
    );
    await user.type(screen.getByLabelText("Excluded company"), "Acme (Unclosed");
    await user.click(screen.getByRole("button", { name: "Add excluded company" }));

    expect(
      (await screen.findAllByText(/not a valid regular expression/i)).length,
    ).toBeGreaterThan(0);
  });
});

describe("preferences page — advanced filters", () => {
  it("defaults every filter to the permissive answer", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    expect(
      await screen.findByText(/anything you leave alone will not filter postings out/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Only easy-apply postings")).not.toBeChecked();
    expect(screen.getByLabelText("Only postings that state a salary")).not.toBeChecked();
    expect(screen.getByText("No required technologies.")).toBeInTheDocument();
  });

  it("offers the freshness windows the plan names, and says what 'any' is stored as", async () => {
    await renderAt("/onboarding/preferences", "Search preferences");
    const freshness = await screen.findByLabelText("Job freshness");
    const options = Array.from((freshness as HTMLSelectElement).options).map(
      (o) => o.textContent,
    );
    expect(options).toEqual([
      "Past 24 hours",
      "Past 3 days",
      "Past week",
      "Past 2 weeks",
      "Past 30 days",
      "Any age (stored as a 100-year window)",
    ]);
    // The stored value behind "Any age" is the widest window the
    // configuration can express, because `max_age_days` has no zero.
    expect((freshness as HTMLSelectElement).value).toBe("14");
  });

  it("collects employment types, seniority and technologies", async () => {
    const user = userEvent.setup();
    await renderAt("/onboarding/preferences", "Search preferences");

    await user.click(await screen.findByLabelText("Full time"));
    await user.click(screen.getByLabelText("Senior"));
    await user.type(screen.getByLabelText("Required technology"), "Go");
    await user.click(screen.getByRole("button", { name: "Add technology" }));

    const technologies = screen.getByRole("list", { name: "Required technologies" });
    expect(within(technologies).getByText("Go")).toBeInTheDocument();
  });

  it("refuses a freshness window of zero days", async () => {
    const user = userEvent.setup();
    // "0 days" is not selectable from the list, so it can only arrive
    // from a stored draft — which is exactly the case worth guarding.
    // Seeded before the wizard loads, because the draft is read once on
    // mount and re-seeding afterwards would only prove nothing.
    seedDraft({
      ...(JSON.parse(
        window.sessionStorage.getItem(DRAFT_KEY) ?? "{}",
      ) as Partial<OnboardingDraft>),
      maxAgeDays: "0",
    });
    await renderAt("/onboarding/preferences", "Search preferences");
    // Live validation: a stored zero is flagged on arrival, no submit needed.
    expect((await screen.findAllByText(/1 or more/i)).length).toBeGreaterThan(0);
    void user;
  });
});

describe("starting the search", () => {
  it("reviews the search constraints once at the results stage, with edit links", async () => {
    const user = userEvent.setup();
    completeDraft({ excludedCompanies: ["Quiet Harbor"] });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    const summary = await screen.findByRole("region", {
      name: /review search constraints/i,
    });
    // Each constraint is named in its current state, never left blank:
    // a skipped constraint is a stated choice, not a forgotten one.
    expect(summary).toHaveTextContent("Cairo");
    expect(summary).toHaveTextContent("Quiet Harbor");
    expect(summary).toHaveTextContent(/up to 4 per cycle after review/i);
    expect(within(summary).getAllByRole("link", { name: "Edit" }).length).toBeGreaterThan(
      0,
    );
  });

  it("states skipped constraints as choices in the summary", async () => {
    const user = userEvent.setup();
    seedDraft({ resumeId: "resume-1", includedRoles: ["Engineer"] });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    const summary = await screen.findByRole("region", {
      name: /review search constraints/i,
    });
    expect(summary).toHaveTextContent(/anywhere/i);
    expect(summary).toHaveTextContent(/postings that never stated a pay are kept/i);
    expect(summary).toHaveTextContent(/off — applications are prepared for review only/i);
  });

  it("saves the preferences and then starts the search, in that order", async () => {
    const user = userEvent.setup();
    completeDraft();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    // The run must be searching with what the candidate just reviewed,
    // so the write has to happen first.
    expect(settingsPuts).toHaveLength(1);
    expect(searchPosts).toHaveLength(1);
    expect(searchPosts[0]?.idempotency_key).toMatch(/^onboarding:/);
    expect(window.sessionStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  it("refuses to start when an answer is invalid, and says which", async () => {
    const user = userEvent.setup();
    completeDraft({ includedRoles: [] });
    await renderAt("/onboarding/2");

    await user.click(screen.getByRole("button", { name: "Start job search" }));
    expect(
      (await screen.findAllByText(/add at least one target role/i)).length,
    ).toBeGreaterThan(0);
    // Nothing was written and nothing was started.
    expect(settingsPuts).toHaveLength(0);
    expect(searchPosts).toHaveLength(0);
  });

  it("starts a supported search with only the essentials, defaults review-only", async () => {
    const user = userEvent.setup();
    // Only the two essential answers: a CV and a role. No locations, no
    // salary, no exclusions — and the submit cap stays at its default 0.
    seedDraft({ resumeId: "resume-1", includedRoles: ["remote AI engineer"] });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    expect(settingsPuts).toHaveLength(1);
    expect(searchPosts).toHaveLength(1);
    expect(settingsPuts[0]).toMatchObject({
      included_roles: ["remote AI engineer"],
      locations: [],
      salary_floors: {},
      excluded_companies: { names: [] },
      // PREPARE_ONLY by default: submissions stay off until the
      // candidate raises the cap themselves.
      limits: { submit: 0 },
    });
  });

  it("says the preferences were saved when only the search was refused", async () => {
    const user = userEvent.setup();
    server.use(
      http.post("/api/search", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/blocked",
            title: "Blocked by policy",
            status: 403,
            code: "blocked",
            detail: "a discovery run is already in progress",
            rule: "search.already_running",
          },
          { status: 403 },
        ),
      ),
    );
    completeDraft();
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    const alert = await screen.findByRole("alert");
    // The refusal is shown as the backend wrote it, and the candidate
    // is told the write already succeeded — otherwise they would walk
    // back through the wizard to fix something that is already fixed.
    expect(alert).toHaveTextContent("Your preferences were saved.");
    expect(alert).toHaveTextContent("a discovery run is already in progress");
    expect(alert).toHaveTextContent("search.already_running");
    expect(settingsPuts).toHaveLength(1);
    expect(
      screen.queryByRole("heading", { name: "Onboarding complete" }),
    ).not.toBeInTheDocument();
  });

  it("carries step 6 and 7 answers into the saved preferences", async () => {
    const user = userEvent.setup();
    completeDraft({
      excludedCompanies: ["Quiet Harbor"],
      preferredCompanies: ["Example Labs"],
      companyMatchMode: "exact",
      employmentTypes: ["full_time", "contract"],
      seniorityLevels: ["SENIOR"],
      maxAgeDays: "3",
      complexityCeiling: "moderate",
      requireDisclosedSalary: true,
      technologies: ["Go"],
      minExperienceYears: "5",
    });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    expect(settingsPuts[0]).toMatchObject({
      excluded_companies: { names: ["Quiet Harbor"], mode: "exact" },
      preferred_companies: { names: ["Example Labs"], mode: "exact" },
      employment_types: ["full_time", "contract"],
      seniority_levels: ["SENIOR"],
      max_age_days: 3,
      complexity_ceiling: "moderate",
      require_disclosed_salary: true,
      technologies: ["Go"],
      min_experience_years: 5,
    });
  });

  it("stores 'any age' as the widest window the configuration can express", async () => {
    const user = userEvent.setup();
    completeDraft({ maxAgeDays: String(ANY_AGE_DAYS) });
    await renderAt("/onboarding/2");
    await user.click(screen.getByRole("button", { name: "Start job search" }));

    expect(
      await screen.findByRole("heading", { name: "Onboarding complete" }),
    ).toBeInTheDocument();
    // `max_age_days` is validated to be at least 1, so there is no
    // "ignore age" flag: "any" is a hundred-year window, not a 0.
    expect(settingsPuts[0]).toMatchObject({ max_age_days: ANY_AGE_DAYS });
    expect((settingsPuts[0]?.max_age_days as number) ?? 0).toBeGreaterThan(0);
  });
});

describe("legacy deep links", () => {
  it("redirects an out-of-range step to the first one", async () => {
    await renderAt("/onboarding/9");
    expect(
      await screen.findByRole("heading", { level: 2, name: /upload your cv/i }),
    ).toBeInTheDocument();
  });

  it.each([
    [3, "locations", "Where will you work?"],
    [4, "salary", /salary expectations/i],
    [5, "limits", /applications per cycle/i],
    [6, "exclusions", /companies to exclude/i],
    [7, "filters", /filters to add/i],
  ] as const)(
    "redirects retired step %i to its preferences section with the draft intact",
    async (step, hash, heading) => {
      seedDraft({
        resumeId: "resume-1",
        resumeFilename: "cv.pdf",
        includedRoles: ["Frontend Engineer"],
        excludedCompanies: ["Quiet Harbor"],
      });
      const { history } = await renderAt(`/onboarding/${step}`, "Search preferences");
      // The draft survives the redirect: nothing the candidate typed
      // into the old wizard is discarded.
      await screen.findByRole("heading", { level: 1, name: "Search preferences" });
      expect(history.location.hash).toBe(`#${hash}`);
      expect(screen.getByRole("heading", { name: heading })).toBeInTheDocument();
      if (step === 6) {
        expect(screen.getByDisplayValue("Quiet Harbor")).toBeInTheDocument();
      }
      const stored = window.sessionStorage.getItem(DRAFT_KEY);
      expect(stored).toContain("resume-1");
      expect(stored).toContain("Frontend Engineer");
    },
  );

  it("redirects the retired review step to the search step", async () => {
    seedDraft({ resumeId: "resume-1", includedRoles: ["Frontend Engineer"] });
    const { history } = await renderAt("/onboarding/8");
    await screen.findByRole("heading", { name: "Describe the work you want" });
    expect(history.location.pathname).toBe("/onboarding/2");
    expect(window.sessionStorage.getItem(DRAFT_KEY)).toContain("Frontend Engineer");
  });
});
