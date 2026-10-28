/**
 * Applications list (spec §34, §75).
 *
 * The list is the funnel's entry point: every application
 * with its status, mode, attempt and dates, filterable by
 * status, with the three states a page can be in — loading,
 * empty, error — each rendered honestly.
 *
 * Company, title, fit score and salary are *not* shown: the
 * application list endpoint returns the application summary, and
 * job detail arrives with the jobs API. Showing a
 * column the API cannot fill would be inventing data, which
 * the truthfulness rule (spec §16) forbids.
 */

import { describe, expect, it } from "vitest";
import { act, renderHook, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { server } from "@/test/server";
import { ApiProblem, api } from "@/lib/api";
import type { StartResponse } from "@/lib/api";

import {
  applicationDetail,
  applicationHandlers,
  applicationList,
  applicationSummary,
  problem,
  reviewHandlers,
  reviewPlan,
  transitionResponse,
} from "./msw";
import {
  applicationKeys,
  useFailApplication,
  useRetryApplication,
  useSkipApplication,
  useSubmitApplication,
} from "./queries";
import { renderAt, waitForRoute } from "./test-render";

const APPLICATIONS = applicationList([
  applicationSummary({
    id: "app-1",
    status: "READY_FOR_REVIEW",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-03T09:05:00Z",
  }),
  applicationSummary({
    id: "app-2",
    status: "SUBMITTED",
    created_at: "2026-10-02T09:00:00Z",
    updated_at: "2026-10-02T11:30:00Z",
  }),
  applicationSummary({
    id: "app-3",
    status: "FAILED",
    blocked_reason: "The vendor refused the submission.",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-01T09:20:00Z",
  }),
]);

describe("applications page", () => {
  it("identifies role and employer and separates creation from confirmed submission", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    const rows = screen.getAllByRole("row");
    // Header + three applications.
    expect(rows).toHaveLength(4);

    const first = rows[1]!;
    expect(within(first).getByText("Ready for review")).toBeInTheDocument();
    expect(
      within(first).getByRole("link", { name: "Review and submit" }),
    ).toBeInTheDocument();
    expect(within(first).getByText("Senior Backend Engineer")).toBeInTheDocument();
    expect(within(first).getByText("Example Labs")).toBeInTheDocument();
    expect(within(first).getByText("Not submitted")).toBeInTheDocument();
    expect(within(first).getByText(/Attempt 1/)).toBeInTheDocument();
    // Applied and Updated are different columns with different
    // dates, so neither assertion can be satisfied by the other.
    expect(within(first).getByText("Oct 1, 2026")).toBeInTheDocument();
    expect(within(first).getByText("Oct 3, 2026")).toBeInTheDocument();
  });

  it("conveys status by label, never by colour alone", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    // Every status is text; a failed application names its reason.
    expect(screen.getByText("Ready for review")).toBeInTheDocument();
    expect(screen.getByText("Submitted")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("The vendor refused the submission.")).toBeInTheDocument();
  });

  it("links each row to its review screen", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    renderAt("/applications");
    await waitForRoute("Applications");

    const review = await screen.findByRole("link", { name: /^Review and submit$/i });
    expect(review).toHaveAttribute("href", "/applications/app-1/review");
  });

  it("filters the list by status", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    const user = userEvent.setup();
    renderAt("/applications");
    await waitForRoute("Applications");

    const filter = screen.getByRole("combobox", { name: /filter by status/i });
    await user.click(filter);
    const failed = await screen.findByRole("option", { name: /^failed/i });
    await user.click(failed);

    expect(
      await screen.findByText("Failed", { selector: "td span" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Ready for review")).not.toBeInTheDocument();
    expect(screen.queryByText("Submitted")).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(2);
  });

  it("filters the list by status from the keyboard", async () => {
    server.use(...applicationHandlers({ list: APPLICATIONS }));
    const user = userEvent.setup();
    renderAt("/applications");
    await waitForRoute("Applications");

    const filter = screen.getByRole("combobox", { name: /filter by status/i });
    filter.focus();
    // The list opens on an arrow key, with "All statuses"
    // highlighted; three downs reaches the failed option.
    await user.keyboard("{ArrowDown}Failed{Enter}");

    expect(
      await screen.findByText("Failed", { selector: "td span" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Submitted")).not.toBeInTheDocument();
  });

  it("shows an empty state when the candidate has no applications", async () => {
    server.use(...applicationHandlers({ list: applicationList([]) }));
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/no applications/i)).toBeInTheDocument();
  });

  it("shows a loading state while the list is in flight, and clears it", async () => {
    let release: (() => void) | null = null;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let requests = 0;
    server.use(
      http.get("/api/applications", async () => {
        requests += 1;
        await gate;
        return HttpResponse.json(APPLICATIONS);
      }),
    );
    renderAt("/applications");

    // The page's own loading state, which names what is loading.
    // The lazy-chunk fallback is labelled "Loading", so this
    // cannot be satisfied by the Suspense boundary.
    const loading = await screen.findByText(/loading applications/i);
    expect(loading.closest("[role=status]")).not.toBeNull();
    // Still in flight: no row has been rendered yet.
    expect(screen.queryAllByRole("row")).toHaveLength(0);

    release!();
    await waitForRoute("Applications");

    expect(requests).toBe(1);
    expect(screen.queryByText(/loading applications/i)).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });

  it("names the reason an error occurred", async () => {
    server.use(
      ...applicationHandlers({
        list: applicationList([]),
        listStatus: 500,
      }),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/something went wrong/i)).toBeInTheDocument();
    expect(screen.getByText(/the application list failed/i)).toBeInTheDocument();
    // An error is not an empty list: the two states must not blur.
    expect(screen.queryByText(/no applications/i)).not.toBeInTheDocument();
  });

  it("maps a not-implemented endpoint to an honest state", async () => {
    server.use(
      http.get("/api/applications", () =>
        problem(
          501,
          "not_implemented",
          "GET /api/applications is declared but not yet implemented.",
        ),
      ),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(screen.getByText(/not available yet/i)).toBeInTheDocument();
    expect(screen.getByText(/declared but not yet implemented/i)).toBeInTheDocument();
    // Honest about what is missing: not "no applications",
    // which would claim the candidate has never applied.
    expect(screen.queryByText(/no applications/i)).not.toBeInTheDocument();
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });

  it("never presents an uncertain submission as applied", async () => {
    server.use(
      ...applicationHandlers({
        list: applicationList([
          applicationSummary({ id: "app-9", status: "SUBMISSION_UNCERTAIN" }),
          applicationSummary({ id: "app-8", status: "SUBMITTED" }),
        ]),
      }),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    const uncertain = screen.getByRole("row", { name: /app-9|uncertain/i });
    expect(within(uncertain).getByText("Submission uncertain")).toBeInTheDocument();
    expect(within(uncertain).getByText(/confirm with the company/i)).toBeInTheDocument();

    // The row that really was submitted still says so, so the
    // distinction is in the data and not in every row reading
    // "needs you".
    const submitted = screen.getByText("Submitted", { selector: "span" }).closest("tr")!;
    expect(within(submitted).getByText("Submitted")).toBeInTheDocument();
    expect(within(submitted).queryByText(/confirm with the company/i)).toBeNull();
  });
});

/**
 * Skip, fail and retry, as they are actually put on the wire.
 *
 * The two screens that offer them are tested where they are used; what
 * is pinned here is the part underneath both: that each event reaches
 * its own path, that a reason is optional rather than invented, that
 * `changed: false` arrives as an answer and not as a rejection, that
 * the mode gate refuses with a sentence worth rendering, and that the
 * run survives a retry but not a failure.
 *
 * The first two run against the *shared* handler set rather than the
 * feature fixtures, because that set is what the browser suite drives
 * and a path missing from it is a path that 404s in e2e.
 */
describe("skip, fail and retry on the wire", () => {
  it("reaches the three paths the API declares, and answers a repeat rather than refusing it", async () => {
    // `app-1` is review-ready, so a skip is a real move out of the
    // table; asking twice is the double-click case.
    const first = await api.skipApplication("app-1");
    expect(first).toEqual({
      application_id: "app-1",
      status: "SKIPPED",
      previous_status: "READY_FOR_REVIEW",
      event: "skip",
      attempt: 1,
      changed: true,
      reason: "",
    });

    const second = await api.skipApplication("app-1");
    // The idempotent answer, not a refusal and not an error: the
    // application is already where the request would put it.
    expect(second.changed).toBe(false);
    expect(second.status).toBe("SKIPPED");
    expect(second.previous_status).toBe("SKIPPED");
    expect(second.event).toBe("skip");

    // `app-3` is BLOCKED, so a retry really does requeue it, and the
    // answer names where it landed.
    const retry = await api.retryApplication("app-3");
    expect(retry).toMatchObject({
      application_id: "app-3",
      event: "retry",
      status: "DISCOVERED",
      previous_status: "BLOCKED",
      changed: true,
    });
  });

  it("sends no body when there is no reason, and only the reason when there is", async () => {
    const bodies: unknown[] = [];
    const paths: string[] = [];
    const record = (event: "skip" | "fail" | "retry") =>
      http.post(`/api/applications/app-1/${event}`, async ({ request }) => {
        bodies.push(await request.json());
        paths.push(new URL(request.url).pathname);
        return HttpResponse.json(transitionResponse({ event }));
      });

    server.use(record("skip"), record("fail"), record("retry"));

    await api.skipApplication("app-1");
    await api.failApplication("app-1", { reason: "  the vendor's form 500ed  " });
    await api.retryApplication("app-1");

    expect(paths).toEqual([
      "/api/applications/app-1/skip",
      "/api/applications/app-1/fail",
      "/api/applications/app-1/retry",
    ]);
    // An omitted reason is an empty body, not a `reason: ""` the
    // backend would have to strip back off, and a supplied one travels
    // verbatim: trimming it is the server's decision, not the client's.
    expect(bodies).toEqual([{}, { reason: "  the vendor's form 500ed  " }, {}]);
  });

  it("refuses to fail or retry outside Review and submit, with a sentence to render", async () => {
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          status: "READY_FOR_REVIEW",
          mode: "PREPARE_ONLY",
          plan: reviewPlan(),
        }),
      }),
    );

    // Skip carries no mode gate - declining an application is not a
    // submission - so it is still answered.
    expect((await api.skipApplication("app-1")).status).toBe("SKIPPED");

    for (const call of [api.failApplication, api.retryApplication]) {
      const error = await call("app-1").then(
        () => null,
        (thrown: unknown) => thrown,
      );
      // The refusal reaches the caller as an `ApiProblem` carrying the
      // backend's own detail, which is what lets a screen render that
      // sentence instead of an apology.
      expect(error).toBeInstanceOf(ApiProblem);
      expect((error as ApiProblem).status).toBe(422);
      expect((error as ApiProblem).message).toContain("PREPARE_ONLY mode");
    }
  });

  it("releases the run on fail and keeps it on retry", async () => {
    const held = () =>
      applicationDetail({
        status: "PREPARING",
        steps_filled: [0, 1],
        fields_filled: ["f-role"],
        attachments: ["resume-1"],
        screenshots: ["https://example.com/shot.png"],
        plan: reviewPlan(),
      });

    server.use(...reviewHandlers({ detail: held() }));
    const failed = await api.failApplication("app-1");
    expect(failed).toMatchObject({ status: "FAILED", changed: true });
    // A screenshot is minted from the run the browser is holding, and
    // failing the run closed that browser and dropped the entry: the
    // next read of the detail reports none, so the link is gone rather
    // than quietly 404ing behind a link the screen still offers.
    expect((await api.getApplication("app-1")).screenshots).toEqual([]);

    // A retry keeps the run - a submission being retried may still
    // hold the browser it crashed in - so the same evidence survives.
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          status: "SUBMITTING",
          steps_filled: [0, 1],
          fields_filled: ["f-role"],
          attachments: ["resume-1"],
          screenshots: ["https://example.com/shot.png"],
          plan: reviewPlan(),
        }),
      }),
    );
    const retried = await api.retryApplication("app-1");
    expect(retried).toMatchObject({
      status: "READY_FOR_REVIEW",
      previous_status: "SUBMITTING",
      changed: true,
    });
    const after = await api.getApplication("app-1");
    expect(after.screenshots).toEqual(["https://example.com/shot.png"]);
    expect(after.steps_filled).toEqual([0, 1]);
  });

  it("invalidates one key per action, chosen from what the transition does to the run", async () => {
    /**
     * Seed a cache, run one transition, and hand the cache back.
     *
     * `isInvalidated` is react-query's own record of which keys a
     * mutation marked stale, so this reads the decision rather than
     * inferring it from the order of network calls.
     */
    async function afterTransition(
      useTransitionHook: (applicationId: string) => ReturnType<typeof useSkipApplication>,
      status: string,
    ) {
      const client = new QueryClient({
        // No `gcTime: 0` here: both keys are seeded with no observer
        // attached, and a zero collection window would remove them
        // before the assertion could read what the mutation decided.
        defaultOptions: { queries: { retry: false } },
      });
      const detail = applicationDetail({ status, plan: reviewPlan() });
      server.use(...reviewHandlers({ detail }));
      // A copy, deliberately: the fixture rewrites the object it holds
      // when it answers a transition, and handing that same object to
      // the cache would let the cache change on its own - which is
      // exactly the fabrication this assertion exists to rule out.
      client.setQueryData(applicationKeys.detail("app-1"), { ...detail });
      client.setQueryData(
        ["applications"],
        applicationList([applicationSummary({ id: "app-1", status })]),
      );

      const { result } = renderHook(() => useTransitionHook("app-1"), {
        wrapper: ({ children }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      });
      await act(async () => {
        await result.current.mutateAsync({});
      });
      return {
        detailInvalidated: client.getQueryState(applicationKeys.detail("app-1"))
          ?.isInvalidated,
        listInvalidated: client.getQueryState(["applications"])?.isInvalidated,
        cachedStatus: client.getQueryData<StartResponse>(applicationKeys.detail("app-1"))
          ?.status,
      };
    }

    // Skip and fail end the run: the browser it was driving is closed
    // and dropped, so the detail that reports the pause, the filled
    // steps and the screenshots has to be read again - it is not a
    // stale status that can be patched, it is a different document.
    const skipped = await afterTransition(useSkipApplication, "READY_FOR_REVIEW");
    expect(skipped.detailInvalidated).toBe(true);
    expect(skipped.listInvalidated).toBe(false);
    // And the status the screen may show is the server's own.
    expect(skipped.cachedStatus).toBe("SKIPPED");

    const failed = await afterTransition(useFailApplication, "READY_FOR_REVIEW");
    expect(failed.detailInvalidated).toBe(true);
    expect(failed.listInvalidated).toBe(false);
    expect(failed.cachedStatus).toBe("FAILED");

    // A retry keeps the run, so nothing the detail holds has gone
    // stale; what moved is the application's status in the list and in
    // the counts that read it. `RETRY` out of `SUBMITTING` lands on
    // `READY_FOR_REVIEW` - never on `SUBMITTING` - and the cached
    // status is that, because it is what the response said.
    const retried = await afterTransition(useRetryApplication, "SUBMITTING");
    expect(retried.listInvalidated).toBe(true);
    expect(retried.detailInvalidated).toBe(false);
    expect(retried.cachedStatus).toBe("READY_FOR_REVIEW");
  });
});

/**
 * Submit safety (spec §53, §45).
 *
 * The submit call is the one request in this client that has to keep
 * the server from doing twice what it was asked once: the API refuses
 * a submit that carries no `Idempotency-Key`, and a key that is not
 * minted for each press is what makes a retry after a dropped
 * response a replay rather than a second application.
 */
describe("the submit carries a key of its own", () => {
  function renderSubmit(applicationId = "app-1") {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const { result } = renderHook(() => useSubmitApplication(applicationId), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    return result;
  }

  it("mints one key per review and reuses it for every press of Submit", async () => {
    const seen: (string | null)[] = [];
    server.use(
      http.post("/api/applications/:id/approve", () =>
        HttpResponse.json({
          application_id: "app-1",
          approved: true,
          authorization_id: "fixture-authorization",
          eeo_legal: "skipped",
        }),
      ),
      http.post("/api/applications/:id/submit", ({ request }) => {
        seen.push(request.headers.get("idempotency-key"));
        return HttpResponse.json({
          application_id: "app-1",
          status: "SUBMITTED",
          submitted: true,
          duplicate: false,
          confirmation: null,
        });
      }),
    );
    const result = renderSubmit();

    // The same review, pressed twice: a second press after a lost
    // response must not look like a new submission to the server.
    await act(async () => {
      await result.current.mutateAsync({
        approval: { approved: true, eeo_legal: "skipped", notes: "" },
        resumeId: null,
        previewToken: "fixture-preview-v1",
      });
      await result.current.mutateAsync({
        approval: { approved: true, eeo_legal: "skipped", notes: "" },
        resumeId: null,
        previewToken: "fixture-preview-v1",
      });
    });

    expect(seen).toHaveLength(2);
    expect(seen[0]).toBeTruthy();
    expect(seen[0]).toBe(seen[1]);
  });

  it("surfaces a 422's field error on the submit rather than swallowing it", async () => {
    server.use(
      http.post("/api/applications/:id/approve", () =>
        HttpResponse.json({
          application_id: "app-1",
          approved: true,
          authorization_id: "fixture-authorization",
          eeo_legal: "skipped",
        }),
      ),
      http.post("/api/applications/:id/submit", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Missing idempotency key",
            status: 422,
            code: "idempotency_key_required",
            detail: "The Idempotency-Key header is required on a submission.",
            errors: [
              {
                field: "Idempotency-Key",
                message: "Send a key that identifies this submission.",
                type: "missing",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    const result = renderSubmit();

    let raised: unknown;
    await act(async () => {
      raised = await result.current
        .mutateAsync({
          approval: { approved: true, eeo_legal: "skipped", notes: "" },
          resumeId: null,
          previewToken: "fixture-preview-v1",
        })
        .catch((error: unknown) => error);
    });

    // The error the review screen renders is the API's own, and it
    // names the header as a field - which is what a 422's `errors`
    // is for.
    expect(raised).toBeInstanceOf(ApiProblem);
    const problem = raised as ApiProblem;
    expect(problem.status).toBe(422);
    expect(problem.code).toBe("idempotency_key_required");
    expect(problem.fieldErrors["Idempotency-Key"]).toContain("Send a key");
  });
});
