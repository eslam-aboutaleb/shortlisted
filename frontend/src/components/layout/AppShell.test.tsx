/** App shell: landmarks, navigation, active route, keyboard reachability. */

import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory } from "@tanstack/react-router";
import { http, HttpResponse } from "msw";

import { ErrorState } from "@/router";
import { createAppRouter } from "@/router";
import { server } from "@/test/server";
import { session } from "@/test/handlers";
import {
  clearToken,
  getSession,
  loadAuthSession,
  loadToken,
  setSession,
  type SessionState,
} from "@/lib/auth";

beforeAll(() => {
  server.listen({ onUnhandledRequest: "bypass" });
});

const ANONYMOUS: SessionState = {
  mode: "local_single_user",
  required: false,
  authenticated: false,
  candidate_id: null,
  display_name: null,
};

afterEach(() => {
  server.resetHandlers();
  // The token and the session are module state, so a sign-in in one test
  // would otherwise still be in force when the next one renders.
  // The shell is still mounted here (cleanup runs in the setup file's
  // afterEach, after this one), so the store reset notifies a live
  // subscriber: wrap it in act like any other state update.
  act(() => {
    clearToken();
    setSession(ANONYMOUS);
  });
});

async function renderAt(path: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const router = createAppRouter();
  const history = createMemoryHistory({ initialEntries: [path] });
  const result = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} history={history} />
    </QueryClientProvider>,
  );
  // The router finishes loading the route asynchronously after the
  // synchronous render; flush that work inside act so the state updates
  // it schedules are part of the test rather than a stray render.
  await act(async () => {
    await router.load();
    // The shell's own effects and the mocked session fetch settle a
    // few macrotasks behind the route load, and the suite's first
    // render pays the one-time initialisation on top.
    for (let i = 0; i < 10; i += 1) {
      await new Promise((resolve) => {
        setTimeout(resolve, 0);
      });
    }
  });
  return result;
}

describe("app shell", () => {
  it("renders every primary navigation item", async () => {
    await renderAt("/");
    const nav = await screen.findByRole("navigation", { name: "Primary" });
    for (const label of [
      "Dashboard",
      "Jobs",
      "Applications",
      "Profile",
      "Resumes",
      "Answer Bank",
      "Settings",
    ]) {
      expect(screen.getAllByRole("link", { name: label }).length).toBeGreaterThan(0);
      expect(nav).toBeInTheDocument();
    }
  });

  it("marks the active route with aria-current, not colour alone", async () => {
    await renderAt("/jobs");
    const active = await screen.findAllByRole("link", { name: "Jobs" });
    expect(active[0]).toHaveAttribute("aria-current", "page");
    expect(screen.getAllByRole("link", { name: "Dashboard" })[0]).not.toHaveAttribute(
      "aria-current",
    );
  });

  it("exposes banner, navigation and main landmarks", async () => {
    await renderAt("/");
    // The shell's banner is the page's one banner landmark, but
    // dom-accessibility-api maps every <header> to the banner role -
    // including page headers inside <main> - so the singular query races
    // the page's content and loses whenever it has rendered. Name the
    // shell's own banner instead: the one holding the brand link.
    const banner = (await screen.findAllByRole("banner")).find(
      (element) => within(element).queryByRole("link", { name: /job agent/i }) !== null,
    );
    expect(banner).toBeDefined();
    expect(screen.getAllByRole("navigation").length).toBeGreaterThan(0);
    expect(screen.getByRole("main")).toBeInTheDocument();
  });

  it("offers a skip link that targets the main region", async () => {
    await renderAt("/");
    const skip = await screen.findByRole("link", { name: /skip to main content/i });
    expect(skip).toHaveAttribute("href", "#main-content");
    expect(document.getElementById("main-content")).toBe(screen.getByRole("main"));
  });

  it("navigates on link activation", async () => {
    const user = userEvent.setup();
    await renderAt("/");
    await user.click((await screen.findAllByRole("link", { name: "Settings" }))[0]!);
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { level: 1, name: "Settings" }),
      ).toBeInTheDocument(),
    );
  });

  it("keyboard-reaches navigation without a pointer", async () => {
    const user = userEvent.setup();
    await renderAt("/");
    await user.tab();
    // The skip link comes first so it is the first stop.
    expect(document.activeElement).toHaveTextContent(/skip to main content/i);
  });

  it("never announces a pause the system did not act on", async () => {
    // The control used to flip to "Resume agent" and announce "Pause
    // requested" while nothing anywhere paused anything — a claim the
    // system had not earned. Until the real queue flags exist, the shell
    // must not offer a live pause control: any control it does offer has
    // to be disabled and say why, and nothing on the page may report a
    // pause nothing acted on.
    await renderAt("/");
    const pause = screen.queryByRole("button", { name: /pause agent/i });
    if (pause !== null) {
      expect(pause).toBeDisabled();
      expect(pause.getAttribute("title")).toMatch(/not wired up yet/i);
    }
    expect(screen.queryByText(/pause requested/i)).toBeNull();
  });

  it("keeps routine agent activity out of the permanent header", async () => {
    await renderAt("/");
    await waitFor(() =>
      expect(document.querySelector('header[role="banner"]')).toBeInTheDocument(),
    );
    expect(screen.queryByText(/^Agent:/)).toBeNull();
  });

  it("offers no sign-out control on the default single-user deployment", async () => {
    await renderAt("/");
    await waitFor(() =>
      expect(document.querySelector('header[role="banner"]')).toBeInTheDocument(),
    );
    // Nothing to sign out of, and a control that greyed itself out would
    // suggest an account management story this deployment does not have.
    expect(screen.queryByRole("button", { name: /sign out/i })).toBeNull();
  });

  it("signs out and lands on the login page when a credential is required", async () => {
    server.use(
      http.get("/api/auth/session", () =>
        HttpResponse.json(
          session({
            required: true,
            authenticated: true,
            candidate_id: "user-1",
            display_name: "Candidate",
          }),
        ),
      ),
    );
    // Read the way `main.tsx` reads it, so the guard and the shell are both
    // working from the same settled store.
    await loadAuthSession();
    const user = userEvent.setup();
    await renderAt("/");

    await user.click(await screen.findByRole("button", { name: /sign out/i }));

    // The sign-in page, because this deployment still requires a credential:
    // a shell whose every page answers 401 would be a worse place to leave
    // someone than the form that can fix it.
    expect(
      await screen.findByRole("heading", { level: 1, name: "Sign in" }),
    ).toBeInTheDocument();
    // Asked of the store rather than of storage: `window.localStorage` is
    // absent in a server-side render and throws in a private window, so a
    // key read straight off it is a crash waiting for the right browser. The
    // store answers what storage would either way.
    expect(loadToken()).toBe("");
    expect(getSession().authenticated).toBe(false);
  });

  it("sends the candidate to the sign-in when the API refuses the credential", async () => {
    server.use(
      http.get("/api/auth/session", () =>
        HttpResponse.json(
          session({
            required: true,
            authenticated: true,
            candidate_id: "user-1",
            display_name: "Candidate",
          }),
        ),
      ),
      // The token the dashboard presents has been refused: the page's own
      // read answers 401, which is where a stale credential is discovered.
      http.get("/api/dashboard/summary", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/authentication_required",
            title: "Sign in required",
            status: 401,
            code: "authentication_required",
            detail: "The stored session is no longer valid.",
          },
          { status: 401 },
        ),
      ),
    );
    setSession({
      ...ANONYMOUS,
      required: true,
      authenticated: true,
      candidate_id: "user-1",
      display_name: "Candidate",
    });
    await renderAt("/");

    // The shell must not leave someone on a page whose every read is refused
    // until they happen to click something: the form that can fix it is where
    // they belong.
    expect(
      await screen.findByRole(
        "heading",
        { level: 1, name: "Sign in" },
        {
          timeout: 5_000,
        },
      ),
    ).toBeInTheDocument();
    // The refused credential is gone, on disk and in the client.
    expect(loadToken()).toBe("");
    expect(getSession().authenticated).toBe(false);
  });
});

describe("page states", () => {
  it("shows the postings rather than a blank page", async () => {
    // The jobs page reads a real list now, so "not blank" means the
    // postings are on screen rather than an empty-state heading.
    await renderAt("/jobs");
    expect(
      await screen.findByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
  });

  it("shows an empty state rather than a blank page when the list is empty", async () => {
    server.use(
      http.get("/api/jobs", () =>
        HttpResponse.json({ items: [], next_cursor: null, has_more: false }),
      ),
    );
    await renderAt("/jobs");
    expect(await screen.findByText(/no jobs discovered/i)).toBeInTheDocument();
  });

  it("maps a 501 problem body to a not-implemented state", async () => {
    // The placeholder pages show an empty state, so the 501 mapping is asserted
    // against the component contract rather than through a route.
    const { ApiProblem } = await import("@/lib/api");
    const problem = new ApiProblem({
      type: "https://job-agent.local/problems/not_implemented",
      title: "Not implemented",
      status: 501,
      code: "not_implemented",
      detail: "GET /api/jobs is declared but not yet implemented.",
    });
    render(<ErrorState error={problem} />);
    expect(screen.getByText(/not available yet/i)).toBeInTheDocument();
  });

  it("names the rule that blocked an action", async () => {
    const { ApiProblem } = await import("@/lib/api");
    const problem = new ApiProblem({
      type: "https://job-agent.local/problems/blocked",
      title: "Blocked by policy",
      status: 403,
      code: "blocked",
      detail: "robots.txt disallows this host",
      rule: "robots_txt",
    });
    render(<ErrorState error={problem} />);
    expect(screen.getByText(/blocked by policy/i)).toBeInTheDocument();
    expect(screen.getByText("robots_txt")).toBeInTheDocument();
  });

  it("announces when a dependency is unavailable, by name", async () => {
    // The dashboard reads the summary and the readiness check
    // independently: an unhealthy API must be announced *and* the
    // page's own data must still render, or one broken dependency
    // blanks the whole landing page.
    server.use(
      http.get("/api/health/ready", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/internal_error",
            title: "Error",
            status: 503,
            code: "internal_error",
            detail: "The object store is not reachable.",
          },
          { status: 503 },
        ),
      ),
    );
    await renderAt("/");
    expect(
      await screen.findByText(/api is not healthy/i, undefined, { timeout: 5_000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(/the object store is not reachable/i)).toBeInTheDocument();
    expect(screen.getByText("New matches")).toBeInTheDocument();
  });
});
