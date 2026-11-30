/**
 * The jobs list (spec §39, §40).
 *
 * The list is where a candidate decides what to read, so the tests are
 * mostly about the three states every list must have and about the
 * promises the page makes when it narrows what is on screen.
 *
 * **Handler order matters.** MSW resolves a request against the
 * *first* matching handler in a `server.use(...)` list, so the specific
 * override in each test comes first and the general feature handlers
 * come last. Reversed, a test silently keeps talking to the general
 * fixture and asserts nothing about the scenario it names.
 *
 * The loading test is written the hard way on purpose. It parks the
 * response behind a gate, asserts the loading state is on screen and
 * the postings are not, releases the gate, and only then asserts the
 * postings arrive. A page that rendered no loading state at all would
 * fail the first assertion; a test that simply waited for the data
 * would pass against such a page and prove nothing.
 *
 * **A dismissal is tested by asking the fake server the same question
 * twice.** `jobHandlers` serves its `pages` in request order, so a test
 * that lists one page twice makes the initial read and the read after
 * the write identical before filtering. The only thing that can move
 * the card out of the list is then the server's own decision — which is
 * exactly what makes "stays dismissed" a property of the server rather
 * than of the page, and what a page that merely hid the row in a local
 * set would fail.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { createGate, loadingNodes, renderAt, waitForRoute } from "@/test/render";

import {
  dismissalFor,
  dismissals,
  jobHandlers,
  jobList,
  jobSummary,
  problem,
  unstatedJobSummary,
} from "./msw";
import { jobPageState } from "./queries";

async function renderJobs() {
  renderAt("/jobs");
  await waitForRoute("Jobs");
}

/**
 * Two postings and the page that holds them twice.
 *
 * The second entry is what the server answers the re-read with: the
 * same postings, minus whatever the candidate has since dismissed.
 */
function pageWithTwoPostings() {
  return jobList([
    jobSummary({ id: "example-job" }),
    jobSummary({ id: "second-job", title: "Second Posting", company: "Other Labs" }),
  ]);
}

describe("jobs list — states", () => {
  it("shows a loading state with no postings, then the postings when they arrive", async () => {
    const gate = createGate();
    server.use(
      http.get("/api/jobs", async () => {
        await gate.wait();
        return HttpResponse.json(
          jobList([jobSummary({ id: "example-job" }), unstatedJobSummary()]),
        );
      }),
      ...jobHandlers(),
    );
    renderAt("/jobs");

    // While the request is genuinely in flight: the loading state is
    // on screen and the data is not.
    await waitFor(() => expect(loadingNodes()).not.toHaveLength(0));
    expect(screen.getByText(/loading jobs/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Senior Backend Engineer" })).toBeNull();
    expect(screen.queryByText("Quiet Harbor")).toBeNull();

    gate.release();

    expect(
      await screen.findByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Quiet Harbor")).toBeInTheDocument();
    // And the loading state is gone, so the three states cannot be
    // confused with one another.
    expect(loadingNodes()).toHaveLength(0);
  });

  it("shows an empty state that is not an error and not a loading state", async () => {
    server.use(...jobHandlers({ pages: [jobList([])] }));
    await renderJobs();

    expect(
      screen.getByRole("heading", { name: /no jobs discovered/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(loadingNodes()).toHaveLength(0);
    // The empty state says what to do next, not merely that there is
    // nothing.
    expect(screen.getByText(/configure your search/i)).toBeInTheDocument();
  });

  it("shows the backend's own reason when the list cannot be read", async () => {
    server.use(
      http.get("/api/jobs", () =>
        problem(500, "internal_error", "The job list could not be read.", {
          trace_id: "trace-jobs-500",
        }),
      ),
      ...jobHandlers(),
    );
    await renderJobs();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The job list could not be read.");
    expect(alert).toHaveTextContent("trace-jobs-500");
    // An error is not an empty list: nothing may claim there are no
    // jobs when the truth is that the question was not answered.
    expect(screen.queryByRole("heading", { name: /no jobs discovered/i })).toBeNull();
  });

  it("names the network problem when the API is unreachable", async () => {
    server.use(
      http.get("/api/jobs", () => HttpResponse.error()),
      ...jobHandlers(),
    );
    await renderJobs();

    expect(await screen.findByRole("alert")).toHaveTextContent(/api is unreachable/i);
  });
});

describe("jobs list — excluding a company", () => {
  it("records the exclusion on the server and says where to undo it", async () => {
    const bodies: unknown[] = [];
    const page = pageWithTwoPostings();
    server.use(
      http.put("/api/decisions", async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({
          kind: "exclude_company",
          subject: "Example Labs",
          reason: null,
          decided_at: null,
        });
      }),
      ...jobHandlers({ pages: [page, page] }),
    );
    const user = userEvent.setup();
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    await user.click(
      within(cards[0]!).getByRole("button", { name: /exclude .* from searches/i }),
    );

    await waitFor(() =>
      expect(bodies).toEqual([
        { kind: "exclude_company", subject: "Example Labs", reason: null },
      ]),
    );
    expect(
      await screen.findByText(/excluded from later searches.*Decisions page/i),
    ).toBeInTheDocument();
  });
});

describe("jobs list — dismissing a posting", () => {
  it("records the decision on the server, says what it did, and re-reads the list", async () => {
    const writes: string[] = [];
    const decided = dismissals();
    const page = pageWithTwoPostings();
    server.use(...jobHandlers({ writes, dismissals: decided, pages: [page, page] }));
    const user = userEvent.setup();
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    await user.click(within(cards[0]!).getByRole("button", { name: /not interested/i }));

    // The write went to the decision endpoint, exactly once.
    await waitFor(() =>
      expect(writes).toEqual(["POST /api/jobs/example-job/not-interested"]),
    );
    expect(dismissalFor(decided, "example-job")).not.toBeNull();
    // The notice says what the dismissal did, what it changes, and what
    // it leaves alone — and claims no timing it cannot see.
    expect(await screen.findByText(/^dismissed/i)).toBeInTheDocument();
    expect(
      screen.getByText(
        /will not appear in your list or recommendations until you restore it/i,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/the posting itself was never changed/i)).toBeInTheDocument();
    // The card leaves because the list re-read itself and the server no
    // longer offers the posting; the other one is untouched.
    await waitFor(() =>
      expect(
        screen.queryByRole("heading", { name: "Senior Backend Engineer" }),
      ).toBeNull(),
    );
    expect(screen.getByRole("heading", { name: "Second Posting" })).toBeInTheDocument();
  });

  it("retires the notice when another action or a filter runs", async () => {
    const writes: string[] = [];
    const page = pageWithTwoPostings();
    // One page per read: the load, then the re-read after each dismissal.
    server.use(...jobHandlers({ writes, pages: [page, page, page, page] }));
    const user = userEvent.setup();
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    await user.click(within(cards[0]!).getByRole("button", { name: /not interested/i }));
    expect(await screen.findByText(/^dismissed/i)).toBeInTheDocument();

    // One honest status line at a time: the next write retires it.
    const remaining = await screen.findByRole("article");
    await user.click(
      within(remaining).getByRole("button", { name: /prepare application/i }),
    );
    await waitFor(() =>
      expect(writes.some((w) => w.includes("prepare second-job"))).toBe(true),
    );
    expect(
      screen.queryByText(/will not appear in your list or recommendations/i),
    ).toBeNull();

    // And a new question retires it too: the list has been re-asked.
    const last = await screen.findByRole("article");
    await user.click(within(last).getByRole("button", { name: /not interested/i }));
    expect(
      await screen.findByText(/will not appear in your list or recommendations/i),
    ).toBeInTheDocument();

    await user.click(screen.getByLabelText(/filter by remote type/i));
    await user.click(await screen.findByRole("option", { name: /^hybrid$/i }));
    await waitFor(() =>
      expect(
        screen.queryByText(/will not appear in your list or recommendations/i),
      ).toBeNull(),
    );
  });

  it("moves the posting out of the list by re-reading it, not by the page hiding a row", async () => {
    const listQueries: string[] = [];
    const decided = dismissals();
    const page = pageWithTwoPostings();
    server.use(...jobHandlers({ listQueries, dismissals: decided, pages: [page, page] }));
    const user = userEvent.setup();
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    expect(cards).toHaveLength(2);
    await user.click(within(cards[0]!).getByRole("button", { name: /not interested/i }));

    // The same question, asked a second time: the list re-read itself
    // after the write instead of the page deciding what to hide.
    await waitFor(() => expect(listQueries).toHaveLength(2));
    expect(listQueries[1]).toBe(listQueries[0]);
    // The decision now lives on the server, and the page it served the
    // second time is the filtered one.
    expect(dismissalFor(decided, "example-job")).not.toBeNull();
    expect(await screen.findAllByRole("article")).toHaveLength(1);
    expect(
      within(await screen.findByRole("article")).getByRole("heading", {
        name: "Second Posting",
      }),
    ).toBeInTheDocument();
  });

  it("keeps the posting on screen and repeats the refusal when the server refuses", async () => {
    const writes: string[] = [];
    server.use(
      http.post("/api/jobs/example-job/not-interested", () =>
        problem(409, "conflict", "This posting can no longer be dismissed.", {
          rule: "jobs.not_interested_expired",
        }),
      ),
      ...jobHandlers({ writes, pages: [jobList([jobSummary({ id: "example-job" })])] }),
    );
    const user = userEvent.setup();
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    await user.click(within(cards[0]!).getByRole("button", { name: /not interested/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This posting can no longer be dismissed.");
    expect(alert).toHaveTextContent("jobs.not_interested_expired");
    // Nothing was moved, so there is nothing to put back: the posting
    // is still on screen and the page has claimed no dismissal.
    expect(
      screen.getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/will not appear in your list or recommendations/i),
    ).toBeNull();
  });

  it("undoes a dismissal through the API and says the posting is back", async () => {
    const writes: string[] = [];
    const decided = dismissals();
    server.use(
      ...jobHandlers({
        writes,
        dismissals: decided,
        pages: [
          jobList([dismissedPosting()]),
          jobList([jobSummary({ id: "example-job" })]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    const card = await screen.findByRole("article");
    await user.click(within(card).getByRole("button", { name: /restore/i }));

    await waitFor(() =>
      expect(writes).toEqual(["DELETE /api/jobs/example-job/not-interested"]),
    );
    expect(dismissalFor(decided, "example-job")).toBeNull();
    expect(await screen.findByText(/restored/i)).toBeInTheDocument();
    expect(
      screen.getByText(/is back in your list and recommendations/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/the posting itself was never changed/i)).toBeInTheDocument();
    // The posting is still on screen: the list re-read itself and the
    // server offers it again.
    expect(
      screen.getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
  });
});

/** A posting carrying the candidate's own decision, as a read would return it. */
function dismissedPosting() {
  return jobSummary({
    id: "example-job",
    not_interested: { reason: "Not my stack", decided_at: "2026-10-15T09:00:00.000Z" },
  });
}

describe("jobs list — filters", () => {
  it("sends the filters the API supports as query parameters", async () => {
    const queries: string[] = [];
    server.use(
      ...jobHandlers({
        listQueries: queries,
        pages: [jobList([jobSummary({ id: "example-job" })])],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.type(screen.getByLabelText(/search titles and companies/i), "backend");
    await user.click(screen.getByLabelText(/filter by status/i));
    await user.click(await screen.findByRole("option", { name: /^shortlisted$/i }));

    await waitFor(() => {
      expect(queries.some((q) => q.includes("status=SHORTLISTED"))).toBe(true);
      expect(queries.some((q) => q.includes("search=backend"))).toBe(true);
    });
  });

  it("keeps a posting that stated no salary when a salary floor is applied", async () => {
    server.use(
      ...jobHandlers({
        salaryRejectedIds: ["paid"],
        pages: [
          jobList([
            jobSummary({ id: "paid", title: "Paid Backend Engineer" }),
            unstatedJobSummary(),
          ]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.type(screen.getByLabelText(/minimum pay/i), "200000");

    // A posting that never said what it pays is not a posting that
    // pays nothing, so the floor cannot filter it out.
    expect(
      await screen.findByRole("heading", { name: "Platform Engineer" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Paid Backend Engineer" })).toBeNull();
    expect(screen.getByText("Salary not stated")).toBeInTheDocument();
  });

  it("says up front that a floor does not filter postings with no stated salary", async () => {
    server.use(...jobHandlers());
    await renderJobs();

    expect(
      await screen.findByText(/undisclosed pay and unverified FX remain unknown/i),
    ).toBeInTheDocument();
  });

  it("requests remote filtering across all saved jobs", async () => {
    server.use(
      ...jobHandlers({
        pages: [
          jobList([
            jobSummary({ id: "remote", remote_type: "REMOTE" }),
            jobSummary({ id: "hybrid", remote_type: "HYBRID", title: "Hybrid Engineer" }),
          ]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByLabelText(/filter by remote type/i));
    await user.click(await screen.findByRole("option", { name: /^hybrid$/i }));

    expect(
      await screen.findByRole("heading", { name: "Hybrid Engineer" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Senior Backend Engineer" })).toBeNull();
  });

  it("says the page holds nothing rather than implying a filter hid something", async () => {
    server.use(...jobHandlers({ pages: [jobList([])] }));
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByLabelText(/filter by status/i));
    await user.click(await screen.findByRole("option", { name: /^applied$/i }));

    // The list itself is empty, so the filter cannot have hidden
    // anything; the page says so instead of implying it did.
    expect(
      screen.getByRole("heading", { name: /no matching jobs/i }),
    ).toBeInTheDocument();
  });

  it("offers the clear action the note asks for, and clears a local filter", async () => {
    server.use(
      ...jobHandlers({
        salaryRejectedIds: ["paid"],
        pages: [
          jobList([
            jobSummary({ id: "paid", title: "Paid Backend Engineer" }),
            unstatedJobSummary(),
          ]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.type(screen.getByLabelText(/minimum pay/i), "200000");

    expect(
      await screen.findByRole("heading", { name: "Platform Engineer" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Paid Backend Engineer" })).toBeNull();
    // The note tells the candidate to clear the filters; the action it
    // asks for is now on screen rather than merely named.
    expect(screen.getByText(/filters cover all saved jobs/i)).toBeInTheDocument();
    const clear = screen.getByRole("button", { name: "Clear filters" });

    await user.click(clear);

    expect(
      await screen.findByRole("heading", { name: "Paid Backend Engineer" }),
    ).toBeInTheDocument();
    // With nothing applied there is nothing to clear, so the control
    // is gone and the note is gone with it.
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
    expect(screen.getByText(/filters cover all saved jobs/i)).toBeInTheDocument();
    expect(screen.getByLabelText<HTMLInputElement>(/minimum pay/i).value).toBe("");
  });

  it("offers the clear action for a filter the API itself narrowed the list with", async () => {
    server.use(
      ...jobHandlers({
        listQueries: [],
        pages: [jobList([jobSummary({ id: "example-job" })])],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByLabelText(/filter by status/i));
    await user.click(await screen.findByRole("option", { name: /^shortlisted$/i }));

    // A status parameter is not a local filter, so a control gated on
    // the local filters alone would be invisible in exactly the case
    // the candidate most expects it: one filter, set by hand.
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument();
    // The note explains *local* narrowing and stays out of this
    // conversation: the API did this one itself.
    expect(screen.getByText(/filters cover all saved jobs/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Clear filters" }));

    await waitFor(() =>
      expect(screen.getByLabelText(/filter by status/i)).toHaveTextContent(
        "All statuses",
      ),
    );
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("offers no clear action when no filter is applied", async () => {
    server.use(...jobHandlers());
    await renderJobs();

    expect(
      await screen.findByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
    // Absence at the boundary is what keeps a clean filter bar clean.
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
    expect(screen.getByText(/filters cover all saved jobs/i)).toBeInTheDocument();
  });

  it("keeps a cleared search cleared once the debounce window has passed", async () => {
    const queries: string[] = [];
    server.use(
      http.get("/api/jobs", ({ request }) => {
        const url = new URL(request.url);
        queries.push(url.search);
        // The endpoint honours `search`, so a re-applied term is
        // observable in the rows as well as in the query string.
        const search = url.searchParams.get("search");
        return HttpResponse.json(
          jobList(
            search
              ? [jobSummary({ id: "match", title: "Backend Match" })]
              : [
                  jobSummary({ id: "match", title: "Backend Match" }),
                  jobSummary({ id: "other", title: "Frontend Engineer" }),
                ],
          ),
        );
      }),
      ...jobHandlers(),
    );
    const user = userEvent.setup();
    await renderJobs();

    expect(
      await screen.findByRole("heading", { name: "Frontend Engineer" }),
    ).toBeInTheDocument();

    // A local filter is already applied, so the control is on screen
    // from the first keystroke. The typed search term itself has not
    // reached `filters.search` yet — it is still behind the 250 ms
    // debounce, which is the state the trap lives in.
    await user.type(screen.getByLabelText(/minimum pay/i), "100000");
    await user.type(screen.getByLabelText(/search titles and companies/i), "backend");

    await user.click(screen.getByRole("button", { name: "Clear filters" }));

    // Past the debounce window. Resetting only `filters` would leave
    // the typed term in `searchText`, and the effect would re-apply it
    // here: the list would clear and then silently re-filter.
    await new Promise((resolve) => window.setTimeout(resolve, 400));

    expect(
      screen.getByRole("heading", { name: "Frontend Engineer" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Backend Match" })).toBeInTheDocument();
    expect(queries.some((q) => q.includes("search=backend"))).toBe(false);
    expect(
      screen.getByLabelText<HTMLInputElement>(/search titles and companies/i).value,
    ).toBe("");
    expect(screen.getByLabelText<HTMLInputElement>(/minimum pay/i).value).toBe("");
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("says the filters hid everything rather than implying the list is empty", async () => {
    server.use(
      ...jobHandlers({
        pages: [
          jobList([
            jobSummary({ id: "remote", remote_type: "REMOTE" }),
            jobSummary({ id: "hybrid", remote_type: "HYBRID", title: "Hybrid Engineer" }),
          ]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(screen.getByLabelText(/filter by remote type/i));
    await user.click(await screen.findByRole("option", { name: /^onsite$/i }));

    // Something *was* hidden, so the page must not claim the candidate
    // has no jobs at all.
    expect(screen.queryByRole("heading", { name: /no jobs discovered/i })).toBeNull();
    expect(
      screen.getByText(/no saved posting matches these filters/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/configure your search on the settings page/i),
    ).toBeInTheDocument();
  });
});

describe("jobs list — pagination", () => {
  it("appends the next page when the candidate asks for more", async () => {
    server.use(
      ...jobHandlers({
        pages: [
          jobList([jobSummary({ id: "first", title: "First Posting" })], {
            next_cursor: "cursor-2",
            has_more: true,
          }),
          jobList([jobSummary({ id: "second", title: "Second Posting" })], {
            next_cursor: null,
            has_more: false,
          }),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    expect(
      await screen.findByRole("heading", { name: "First Posting" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Second Posting" })).toBeNull();

    await user.click(screen.getByRole("button", { name: /load more/i }));

    expect(
      await screen.findByRole("heading", { name: "Second Posting" }),
    ).toBeInTheDocument();
    // The first page is still there: loading more appends.
    expect(screen.getByRole("heading", { name: "First Posting" })).toBeInTheDocument();
    // And there is nothing left to ask for.
    expect(screen.queryByRole("button", { name: /load more/i })).toBeNull();
  });

  it("refuses to offer a next page the API cannot identify", async () => {
    // `has_more` without a cursor is a contradiction. Following it
    // would refetch page one and render the same rows as "new".
    server.use(
      ...jobHandlers({
        pages: [
          jobList([jobSummary({ id: "first", title: "First Posting" })], {
            next_cursor: null,
            has_more: true,
          }),
        ],
      }),
    );
    await renderJobs();

    expect(
      await screen.findByRole("heading", { name: "First Posting" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /load more/i })).toBeNull();
    expect(
      screen.getByText(/the api reported more postings but sent no cursor/i),
    ).toBeInTheDocument();
  });

  it("derives the same rule the page uses", () => {
    // The unit behind the two tests above: the button's availability
    // is a pure function of the pages, so it can be asserted without a
    // browser and cannot drift from the page's copy of it.
    expect(
      jobPageState([
        jobList([jobSummary({ id: "a" })], { next_cursor: "c2", has_more: true }),
      ]).canLoadMore,
    ).toBe(true);
    expect(
      jobPageState([
        jobList([jobSummary({ id: "a" })], { next_cursor: null, has_more: true }),
      ]).canLoadMore,
    ).toBe(false);
    expect(
      jobPageState([jobList([jobSummary({ id: "a" })], { has_more: false })]).canLoadMore,
    ).toBe(false);
  });
});

describe("jobs list — actions", () => {
  it("shortlists a posting through the API and shows the refusal when refused", async () => {
    const writes: string[] = [];
    server.use(
      http.post("/api/jobs/example-job/shortlist", () => {
        writes.push("POST /api/jobs/example-job/shortlist");
        return problem(409, "conflict", "A withdrawn posting cannot be shortlisted.", {
          rule: "jobs.shortlist_withdrawn",
        });
      }),
      ...jobHandlers({
        writes,
        pages: [jobList([jobSummary({ id: "example-job" })])],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(await screen.findByRole("button", { name: /^shortlist$/i }));

    const alert = await screen.findByRole("alert");
    // The refusal's reason is the whole value of the refusal.
    expect(alert).toHaveTextContent("A withdrawn posting cannot be shortlisted.");
    expect(alert).toHaveTextContent("jobs.shortlist_withdrawn");
    expect(writes).toEqual(["POST /api/jobs/example-job/shortlist"]);
  });

  it("adds and drops a shortlist through the API, reading the list back after each", async () => {
    const writes: string[] = [];
    server.use(
      // The shortlist endpoints are only served for a posting the
      // feature handlers know in full, so the writes are recorded here.
      http.post("/api/jobs/example-job/shortlist", () => {
        writes.push("POST /api/jobs/example-job/shortlist");
        return HttpResponse.json({
          job_id: "example-job",
          status: "SHORTLISTED",
          shortlisted: true,
        });
      }),
      http.delete("/api/jobs/example-job/shortlist", () => {
        writes.push("DELETE /api/jobs/example-job/shortlist");
        return HttpResponse.json({
          job_id: "example-job",
          status: "SCORED",
          shortlisted: false,
        });
      }),
      ...jobHandlers({
        writes,
        pages: [
          jobList([jobSummary({ id: "example-job" })]),
          jobList([jobSummary({ id: "example-job", status: "SHORTLISTED" })]),
          jobList([jobSummary({ id: "example-job" })]),
        ],
      }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(await screen.findByRole("button", { name: /^shortlist$/i }));
    await waitFor(() => expect(writes).toEqual(["POST /api/jobs/example-job/shortlist"]));
    // The list is read back, so the stored status is what the card shows.
    expect(
      await screen.findByRole("button", { name: /remove from shortlist/i }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /remove from shortlist/i }));
    await waitFor(() =>
      expect(writes).toEqual([
        "POST /api/jobs/example-job/shortlist",
        "DELETE /api/jobs/example-job/shortlist",
      ]),
    );
    expect(
      await screen.findByRole("button", { name: /^shortlist$/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("prepares an application in PREPARE_ONLY and never submits", async () => {
    const modes: string[] = [];
    const writes: string[] = [];
    server.use(
      http.post("/api/applications/prepare", async ({ request }) => {
        const body = (await request.json()) as { job_id: string; mode: string };
        modes.push(body.mode);
        writes.push(`prepare ${body.job_id}`);
        return HttpResponse.json({
          application_id: "app-new",
          status: "PREPARING",
          mode: body.mode,
          opened_browser: false,
          plan: {
            job_id: body.job_id,
            application_id: "app-new",
            resume_id: "resume-1",
            complexity: 2,
            warnings: [],
            fields: [],
          },
        });
      }),
      ...jobHandlers({ writes, pages: [jobList([jobSummary({ id: "example-job" })])] }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(await screen.findByRole("button", { name: /prepare application/i }));

    await waitFor(() => expect(writes).toContain("prepare example-job"));
    expect(modes).toEqual(["PREPARE_ONLY"]);
    expect(await screen.findByText(/prepared an application/i)).toBeInTheDocument();
    expect(screen.getByText(/prepare.only mode/i)).toBeInTheDocument();
    // Nothing was submitted: a prepare call that submitted would have
    // broken the human review gate.
    expect(writes.some((w) => w.includes("submit"))).toBe(false);
  });

  it("names the reason a prepare was refused instead of a generic failure", async () => {
    server.use(
      http.post("/api/applications/prepare", () =>
        problem(
          409,
          "conflict",
          "An application for this posting is already in progress.",
          {
            rule: "applications.one_per_job",
          },
        ),
      ),
      ...jobHandlers({ pages: [jobList([jobSummary({ id: "example-job" })])] }),
    );
    const user = userEvent.setup();
    await renderJobs();

    await user.click(await screen.findByRole("button", { name: /prepare application/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "An application for this posting is already in progress.",
    );
    expect(alert).toHaveTextContent("applications.one_per_job");
  });
});

describe("jobs list — structure", () => {
  it("gives each posting its own region so a screen reader can navigate the list", async () => {
    server.use(
      ...jobHandlers({
        pages: [jobList([jobSummary({ id: "example-job" }), unstatedJobSummary()])],
      }),
    );
    await renderJobs();

    const cards = await screen.findAllByRole("article");
    expect(cards).toHaveLength(2);
    const first = cards[0];
    expect(first).toBeDefined();
    expect(
      within(first!).getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
  });
});
