/**
 * The sign-in page.
 *
 * The tests are written against what the page is actually for:
 *
 *  - **A sign-in returns the candidate where they were going.** The router
 *    guard refuses the path, so this form is what puts them back on it. A
 *    sign-in that always landed on the dashboard would quietly lose the page
 *    the candidate asked for, which is the one thing the page promises.
 *  - **A token is stored before the navigation.** The destination page's
 *    very first request carries it, or the candidate arrives on a page that
 *    answers 401.
 *  - **What the browser can check is never sent.** An address with no `@`
 *    is a field error, not a round trip, and a refusal that names a field
 *    has to mark that field rather than only the summary.
 */

import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryHistory } from "@tanstack/react-router";
import { http, HttpResponse } from "msw";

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
  // The token and the session are module state, so one test's sign-in would
  // otherwise be the next test's starting point.
  // The shell is still mounted here (cleanup runs in the setup file's
  // afterEach, after this one), so the store reset notifies a live
  // subscriber: wrap it in act like any other state update.
  act(() => {
    clearToken();
    setSession(ANONYMOUS);
  });
});

function renderAt(path: string) {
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
  return { ...view, history, router };
}

/** A login handler that records what it was sent and answers like the API. */
function loginHandlers(
  sent: Array<Record<string, string>>,
  token = "test-session-token",
): Array<ReturnType<typeof http.post>> {
  return [
    http.post("/api/auth/login", async ({ request }) => {
      sent.push((await request.json()) as Record<string, string>);
      return HttpResponse.json(
        session({
          required: true,
          authenticated: true,
          token,
          candidate_id: "user-1",
          display_name: "candidate@example.com",
        }),
      );
    }),
  ];
}

async function fillAndSubmit(email: string, password: string) {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText(/^email$/i), email);
  // `user.type` parses its argument as key descriptors, so an empty
  // string is an error rather than a no-op. An empty field is already
  // empty: there is nothing to type into it.
  if (password) {
    await user.type(screen.getByLabelText(/^password$/i), password);
  }
  await user.click(screen.getByRole("button", { name: /sign in/i }));
  // The sign-in answers over the mocked API on real I/O turns after the
  // click, and the session store notifies the moment it answers. Keep one
  // act scope open across that whole settle - polling by hand, because
  // waitFor may not nest inside act - so the store update and the
  // navigation it triggers render as part of the test, not after it.
  await act(async () => {
    for (let i = 0; i < 10; i += 1) {
      await new Promise((resolve) => {
        setTimeout(resolve, 0);
      });
    }
  });
  return user;
}

/**
 * The credential the store is holding, asked of the store rather than of
 * storage.
 *
 * Reading `window.localStorage` directly would assert on an implementation
 * detail of the browser rather than on what the app will present next time:
 * it is absent in a server-side render, absent in Node without a storage flag,
 * and it throws outright in a private window. The store is built to answer all
 * three - what storage holds, or the in-memory copy this tab is presenting -
 * so a refused sign-in has to show gone and an accepted one has to show
 * present when asked of it.
 */
function storedToken(): string {
  return loadToken();
}

describe("sign in — the form itself", () => {
  it("labels both fields and offers one way to submit", async () => {
    renderAt("/login");

    expect(
      await screen.findByRole("heading", { level: 1, name: "Sign in" }),
    ).toBeInTheDocument();
    // Every control is named by a label rather than by position, so a screen
    // reader announces what to type.
    expect(screen.getByLabelText(/^email$/i)).toHaveAttribute("type", "email");
    expect(screen.getByLabelText(/^password$/i)).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: /^sign in$/i })).toBeEnabled();
  });

  it("refuses an address with no @ before it sends anything", async () => {
    const sent: Array<Record<string, string>> = [];
    server.use(...loginHandlers(sent));
    renderAt("/login");

    await fillAndSubmit("not-an-email", "hunter2");

    expect(await screen.findByText(/enter an email address/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^email$/i)).toHaveAttribute("aria-invalid", "true");
    expect(sent).toHaveLength(0);
  });

  it("refuses an empty password before it sends anything", async () => {
    const sent: Array<Record<string, string>> = [];
    server.use(...loginHandlers(sent));
    renderAt("/login");

    await fillAndSubmit("candidate@example.com", "");

    expect(await screen.findByText(/enter your password/i)).toBeInTheDocument();
    expect(sent).toHaveLength(0);
  });
});

describe("sign in — a refusal", () => {
  it("shows a refused sign-in in the server's own words", async () => {
    server.use(
      http.post("/api/auth/login", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/authentication_required",
            title: "Sign in refused",
            status: 401,
            code: "authentication_required",
            detail: "Those credentials were not recognised.",
          },
          { status: 401 },
        ),
      ),
    );
    renderAt("/login");

    await fillAndSubmit("candidate@example.com", "wrong-password");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Those credentials were not recognised.");
    // A refused sign-in leaves no token behind to present again.
    expect(storedToken()).toBe("");
    expect(getSession().authenticated).toBe(false);
  });

  it("marks the field the server refused", async () => {
    server.use(
      http.post("/api/auth/login", () =>
        HttpResponse.json(
          {
            type: "https://job-agent.local/problems/validation_error",
            title: "Check the email",
            status: 422,
            code: "validation_error",
            detail: "Check the email address.",
            errors: [
              {
                field: "email",
                message: "This address is not registered.",
                type: "value_error",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderAt("/login");

    await fillAndSubmit("stranger@example.com", "hunter2");

    expect(
      await screen.findByText(/this address is not registered/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/^email$/i)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText(/^email$/i)).toHaveAccessibleDescription(
      /this address is not registered/i,
    );
    expect(storedToken()).toBe("");
  });

  it("names a network failure as one", async () => {
    server.use(http.post("/api/auth/login", () => HttpResponse.error()));
    renderAt("/login");

    await fillAndSubmit("candidate@example.com", "hunter2");

    // A request that never reached anyone who could refuse it is not a
    // refusal, and must not be shown as one.
    expect(await screen.findByRole("alert")).toHaveTextContent(/unreachable/i);
  });
});

describe("sign in — where it lands", () => {
  it("returns the candidate to the path the guard refused", async () => {
    const sent: Array<Record<string, string>> = [];
    const tokens: Array<string | null> = [];
    server.use(
      http.get("/api/auth/session", () => HttpResponse.json(session({ required: true }))),
      ...loginHandlers(sent),
      http.get("/api/jobs", ({ request }) => {
        tokens.push(request.headers.get("x-api-token"));
        return HttpResponse.json({ items: [], next_cursor: null, has_more: false });
      }),
    );
    // The session is read before the first render exactly as `main.tsx` does,
    // so the guard has something to read.
    await loadAuthSession();
    const { router } = renderAt("/jobs");

    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));

    await fillAndSubmit("candidate@example.com", "hunter2");
    await act(async () => {
      await router.latestLocationPromise;
    });

    // Back where they were going, not on the dashboard.
    expect(
      await screen.findByRole("heading", { level: 1, name: "Jobs" }),
    ).toBeInTheDocument();
    await act(async () => {
      for (let i = 0; i < 10; i += 1) {
        await new Promise((resolve) => {
          setTimeout(resolve, 0);
        });
      }
    });
    await waitFor(() => expect(router.state.location.pathname).toBe("/jobs"));
    expect(sent).toEqual([{ email: "candidate@example.com", password: "hunter2" }]);
    // The token survived the navigation and rode the first request the
    // destination page made.
    expect(storedToken()).toBe("test-session-token");
    expect(getSession().authenticated).toBe(true);
    expect(tokens).toContain("test-session-token");
  });

  it("lands on the dashboard when the sign-in was not a detour", async () => {
    const sent: Array<Record<string, string>> = [];
    server.use(...loginHandlers(sent));
    const { router } = renderAt("/login");

    await fillAndSubmit("candidate@example.com", "hunter2");

    await waitFor(() => expect(router.state.location.pathname).toBe("/"));
    await act(async () => {
      await router.latestLocationPromise;
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeInTheDocument();
  });
});
