/**
 * The applications list's page boundary (spec §75).
 *
 * The list is one page of the candidate's applications, newest first.
 * It used to render as though it were all of them: a candidate with
 * more applications than one page silently lost the older ones, with
 * nothing on screen saying a boundary had been passed.
 *
 * What is pinned here is the boundary itself — the rows that are
 * loaded, the control that asks for the next page, and the honest
 * answer when the API says more without sending a cursor to read them
 * with. The cursor stays opaque: the page replays the one the API
 * handed it and never builds one.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import type { ApplicationListResponse, ApplicationSummary } from "@/lib/api";

import { applicationSummary } from "./msw";
import { applicationPageState } from "./queries";
import { renderAt, waitForRoute } from "./test-render";

/** A page-agnostic summary, so the rows read as the API wrote them. */
function summary(overrides: Partial<ApplicationSummary>): ApplicationSummary {
  return applicationSummary({
    id: "app-x",
    job_id: "job-1",
    status: "READY_FOR_REVIEW",
    mode: "AUTOPILOT",
    attempt: 1,
    blocked_reason: null,
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-01T09:00:00Z",
    ...overrides,
  });
}

function page(
  items: ApplicationSummary[],
  has_more: boolean,
  next_cursor: string | null,
): ApplicationListResponse {
  return { items, next_cursor, has_more };
}

describe("application pagination", () => {
  it("flattens the loaded pages and names what can still be loaded", () => {
    // `applicationPageState` is the reducer the page renders from, so
    // the three cases the API can answer are pinned here rather than
    // inferred from a table.
    const first = page([summary({ id: "app-1" })], true, "cursor-2");
    const second = page(
      [summary({ id: "app-2" }), summary({ id: "app-3" })],
      false,
      null,
    );

    expect(applicationPageState([first])).toMatchObject({
      hasMore: true,
      canLoadMore: true,
      nextCursor: "cursor-2",
    });
    expect(applicationPageState([first, second]).items.map((item) => item.id)).toEqual([
      "app-1",
      "app-2",
      "app-3",
    ]);
    // The second page said it was the last, so `has_more` is read from
    // the page the candidate is standing on and the boundary closes.
    expect(applicationPageState([first, second])).toMatchObject({
      hasMore: false,
      canLoadMore: false,
    });

    // More without a cursor to read them with is a boundary, not a
    // button: a second press would refetch the first page.
    const cursorless = page([summary({ id: "app-1" })], true, null);
    expect(applicationPageState([cursorless])).toMatchObject({
      hasMore: true,
      canLoadMore: false,
    });
  });

  it("loads the next page when asked, without losing the rows already shown", async () => {
    const first = page(
      [
        summary({ id: "app-1", status: "SUBMITTED" }),
        summary({ id: "app-2", status: "READY_FOR_REVIEW" }),
      ],
      true,
      "cursor-2",
    );
    const second = page([summary({ id: "app-3", status: "FAILED" })], false, null);
    const cursors: (string | null)[] = [];

    server.use(
      http.get("/api/applications", ({ request }) => {
        const cursor = new URL(request.url).searchParams.get("cursor");
        cursors.push(cursor);
        return HttpResponse.json(cursor === null ? first : second);
      }),
    );
    const user = userEvent.setup();
    renderAt("/applications");
    await waitForRoute("Applications");

    // The first page, and not the last word.
    expect(screen.getByRole("row", { name: /app-1/i })).toBeInTheDocument();
    expect(screen.queryByRole("row", { name: /app-3/i })).toBeNull();
    const more = screen.getByRole("button", { name: /load more applications/i });

    await user.click(more);

    // The cursor is the API's own, replayed verbatim; the second page's
    // rows join the first's rather than replacing them.
    await waitFor(() => expect(cursors).toContain("cursor-2"));
    expect(await screen.findByRole("row", { name: /app-3/i })).toBeInTheDocument();
    expect(screen.getByRole("row", { name: /app-1/i })).toBeInTheDocument();
    // Nothing left to load, so the control goes instead of pretending.
    expect(screen.queryByRole("button", { name: /load more applications/i })).toBeNull();
  });

  it("says so when there are more applications but no cursor to read them with", async () => {
    server.use(
      http.get("/api/applications", () =>
        HttpResponse.json(page([summary({ id: "app-1" })], true, null)),
      ),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(
      await screen.findByText(/no cursor to read the next page/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /load more applications/i })).toBeNull();
  });

  it("keeps the one-page list free of a boundary it does not have", async () => {
    // A single complete page must not hint at more: a "Load more" on a
    // list that is finished is a claim about the data, not a courtesy.
    server.use(
      http.get("/api/applications", () =>
        HttpResponse.json(page([summary({ id: "app-1" })], false, null)),
      ),
    );
    renderAt("/applications");
    await waitForRoute("Applications");

    expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /load more applications/i })).toBeNull();
    expect(screen.queryByText(/no cursor to read the next page/i)).toBeNull();
  });
});
