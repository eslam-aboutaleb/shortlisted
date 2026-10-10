/** App shell: landmarks, navigation, active route, keyboard reachability. */

import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory } from "@tanstack/react-router";

import { ErrorState } from "@/router";
import { createAppRouter } from "@/router";
import { server } from "@/test/server";
import { http, HttpResponse } from "msw";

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

afterEach(() => server.resetHandlers());

function renderAt(path: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const router = createAppRouter();
  const history = createMemoryHistory({ initialEntries: [path] });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} history={history} />
    </QueryClientProvider>,
  );
}

describe("app shell", () => {
  it("renders every primary navigation item", async () => {
    renderAt("/");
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
    renderAt("/jobs");
    const active = await screen.findAllByRole("link", { name: "Jobs" });
    expect(active[0]).toHaveAttribute("aria-current", "page");
    expect(screen.getAllByRole("link", { name: "Dashboard" })[0]).not.toHaveAttribute(
      "aria-current",
    );
  });

  it("exposes banner, navigation and main landmarks", async () => {
    renderAt("/");
    expect(await screen.findByRole("banner")).toBeInTheDocument();
    expect(screen.getAllByRole("navigation").length).toBeGreaterThan(0);
    expect(screen.getByRole("main")).toBeInTheDocument();
  });

  it("offers a skip link that targets the main region", async () => {
    renderAt("/");
    const skip = await screen.findByRole("link", { name: /skip to main content/i });
    expect(skip).toHaveAttribute("href", "#main-content");
    expect(document.getElementById("main-content")).toBe(screen.getByRole("main"));
  });

  it("navigates on link activation", async () => {
    const user = userEvent.setup();
    renderAt("/");
    await user.click((await screen.findAllByRole("link", { name: "Settings" }))[0]!);
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { level: 1, name: "Settings" }),
      ).toBeInTheDocument(),
    );
  });

  it("keyboard-reaches navigation without a pointer", async () => {
    const user = userEvent.setup();
    renderAt("/");
    await user.tab();
    // The skip link comes first so it is the first stop.
    expect(document.activeElement).toHaveTextContent(/skip to main content/i);
  });

  it("never announces a pause the system did not act on", () => {
    // The control used to flip to "Resume agent" and announce "Pause
    // requested" while nothing anywhere paused anything — a claim the
    // system had not earned. Until the real queue flags exist, the shell
    // must not offer a live pause control: any control it does offer has
    // to be disabled and say why, and nothing on the page may report a
    // pause nothing acted on.
    renderAt("/");
    const pause = screen.queryByRole("button", { name: /pause agent/i });
    if (pause !== null) {
      expect(pause).toBeDisabled();
      expect(pause.getAttribute("title")).toMatch(/not wired up yet/i);
    }
    expect(screen.queryByText(/pause requested/i)).toBeNull();
  });

  it("conveys agent status as text, not colour alone", async () => {
    renderAt("/");
    await waitFor(() => expect(screen.getByText(/^Agent:/)).toBeInTheDocument());
    // A textual label accompanies the glyph.
    expect(screen.getByText(/Agent:/).parentElement?.textContent).toMatch(
      /Idle|Running|Needs your input|Paused/,
    );
  });
});

describe("page states", () => {
  it("shows the postings rather than a blank page", async () => {
    // The jobs page reads a real list now, so "not blank" means the
    // postings are on screen rather than an empty-state heading.
    renderAt("/jobs");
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
    renderAt("/jobs");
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
    renderAt("/");
    expect(
      await screen.findByText(/api is not healthy/i, undefined, { timeout: 5_000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(/the object store is not reachable/i)).toBeInTheDocument();
    expect(screen.getByText("New matches")).toBeInTheDocument();
  });
});
