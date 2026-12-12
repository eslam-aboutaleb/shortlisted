/**
 * The job-search bar on the dashboard.
 *
 * The box is the search: what the candidate types is read by the model
 * into the filters it names, and those filters then fill the controls
 * beside it. The three tests below are the three properties that make
 * that honest rather than theatrical - the parsed filters become
 * visible, the candidate's own edits survive a parse, and a search the
 * model could not read still runs as written instead of silently
 * filtering nothing.
 *
 * The candidate-wins test is the one that matters most: a box that
 * overwrites an edit with the model's phrasing would quietly discard
 * what the candidate typed, and nothing else in the flow would say so.
 */

import { describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderInRouter } from "@/test/render";

import { JobSearchBar } from "./JobSearchBar";
import type { SearchOverrides } from "@/lib/api";

function parseHandler(body: Record<string, unknown>) {
  server.use(
    http.post("/api/search/parse", () => HttpResponse.json(body)),
    http.post("/api/search", () =>
      HttpResponse.json({
        run_id: "run-1",
        run_key: "run-1",
        status: "QUEUED",
        replayed: false,
      }),
    ),
  );
}

const PARSED_AI_REMOTE_EUROPE = {
  query: "ai engineer remote in europe",
  understood: true,
  overrides: {
    included_roles: ["AI engineer"],
    locations: ["Europe"],
    workplace_types: ["REMOTE"],
    seniority_levels: ["SENIOR"],
    technologies: [],
    employment_types: [],
    industries: [],
  },
  summary: "AI engineer · Remote · Senior · in Europe",
};

function noop() {}

describe("JobSearchBar", () => {
  it("reads the typed query into the filters beside it", async () => {
    parseHandler(PARSED_AI_REMOTE_EUROPE);
    const user = userEvent.setup();
    await renderInRouter(<JobSearchBar onSearch={noop} isSearching={false} />);

    await user.type(
      screen.getByLabelText(/describe the job/i),
      "ai engineer remote in europe",
    );
    await user.click(screen.getByRole("button", { name: /search jobs/i }));

    // The parse is acknowledged in the candidate's own words, and each
    // field the model named is visible rather than applied invisibly.
    expect(await screen.findByText(/search jobs for:/i)).toHaveTextContent(
      /AI engineer · Remote · Senior · in Europe/,
    );
    await waitFor(() =>
      expect(screen.getByLabelText(/^role$/i)).toHaveValue("AI engineer"),
    );
    expect(screen.getByLabelText(/location/i)).toHaveValue("Europe");
    expect(screen.getByLabelText(/workplace/i)).toHaveValue("REMOTE");
    expect(screen.getByLabelText(/seniority/i)).toHaveValue("SENIOR");
  });

  it("hands the search the filters the box collected", async () => {
    parseHandler(PARSED_AI_REMOTE_EUROPE);
    const calls: SearchOverrides[] = [];
    const onSearch = (overrides: SearchOverrides) => calls.push(overrides);
    const user = userEvent.setup();
    await renderInRouter(<JobSearchBar onSearch={onSearch} isSearching={false} />);

    await user.type(
      screen.getByLabelText(/describe the job/i),
      "ai engineer remote in europe",
    );
    await user.click(screen.getByRole("button", { name: /search jobs/i }));

    // What the box searched for, in the terms the backend accepts: one
    // entry per named field, and no entry for a field the query and the
    // candidate both left empty - an empty override would replace the
    // saved preference with nothing.
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toEqual({
      included_roles: ["AI engineer"],
      locations: ["Europe"],
      workplace_types: ["REMOTE"],
      seniority_levels: ["SENIOR"],
    });
  });

  it("keeps the candidate's own field when the box is rephrased", async () => {
    parseHandler(PARSED_AI_REMOTE_EUROPE);
    const user = userEvent.setup();
    await renderInRouter(<JobSearchBar onSearch={noop} isSearching={false} />);

    await user.type(screen.getByLabelText(/^role$/i), "Backend Engineer");
    await user.type(
      screen.getByLabelText(/describe the job/i),
      "ai engineer remote in europe",
    );
    await user.click(screen.getByRole("button", { name: /search jobs/i }));

    // The parse filled the fields the candidate left empty, and left the
    // one they had typed into alone: "Backend Engineer" survives.
    await waitFor(() => expect(screen.getByLabelText(/location/i)).toHaveValue("Europe"));
    expect(screen.getByLabelText(/^role$/i)).toHaveValue("Backend Engineer");
  });

  it("sends the engagement kind in the vocabulary the API spells out", async () => {
    const calls: SearchOverrides[] = [];
    const onSearch = (overrides: SearchOverrides) => calls.push(overrides);
    const user = userEvent.setup();
    await renderInRouter(<JobSearchBar onSearch={onSearch} isSearching={false} />);

    await user.type(screen.getByLabelText(/describe the job/i), "ai engineer");
    await user.selectOptions(screen.getByLabelText(/^employment$/i), "full_time");
    await user.click(screen.getByRole("button", { name: /search jobs/i }));

    // The search's own vocabulary spells the engagement kinds out in
    // lower case, unlike the arrangements and levels: sending the
    // constant instead had the API refuse the whole search with a 422
    // before it ever started.
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toEqual({
      included_roles: ["ai engineer"],
      employment_types: ["full_time"],
    });
  });

  it("says so when the typed query named nothing usable", async () => {
    parseHandler({
      query: "hello there",
      understood: false,
      overrides: {},
      summary: "",
    });
    const user = userEvent.setup();
    await renderInRouter(<JobSearchBar onSearch={noop} isSearching={false} />);

    await user.type(screen.getByLabelText(/describe the job/i), "hello there");
    await user.click(screen.getByRole("button", { name: /search jobs/i }));

    // The box does not pretend: an unread query is said to be unread,
    // rather than being run as an empty search that looks broken.
    expect(await screen.findByText(/searched as written/i)).toBeInTheDocument();
  });
});

it("keeps parsed residence and worldwide scope separate from employer markets", async () => {
  parseHandler({
    ...PARSED_AI_REMOTE_EUROPE,
    overrides: {
      included_roles: ["AI engineer"],
      locations: ["US"],
      workplace_types: ["REMOTE"],
      eligibility_country: "EG",
      include_worldwide_remote: true,
      remote_scope: "global",
      technologies: ["Python"],
    },
    summary: "AI engineer · Remote · in US · resident in EG · include worldwide remote",
  });
  const onSearch = vi.fn();
  const user = userEvent.setup();
  await renderInRouter(<JobSearchBar onSearch={onSearch} isSearching={false} />);
  await user.type(
    screen.getByRole("searchbox"),
    "US employers hiring worldwide; I live in Egypt",
  );
  await user.click(screen.getByRole("button", { name: "Search jobs" }));
  await waitFor(() =>
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        locations: ["US"],
        eligibility_country: "EG",
        include_worldwide_remote: true,
        remote_scope: "global",
        technologies: ["Python"],
      }),
    ),
  );
  expect(screen.getByLabelText("Location")).toHaveValue("US");
});
