/**
 * The job card (spec §39, §40).
 *
 * The card is the densest honesty surface in the product: it puts a
 * fit score, a salary, a status and a set of warnings in front of a
 * candidate deciding what to read next. Every test here exists
 * because a plausible-looking card can lie:
 *
 *  - an unscored posting rendered as "0% fit" claims a measurement
 *    nobody took;
 *  - a posting with no stated salary rendered as a number claims the
 *    vendor quoted one;
 *  - a status conveyed by colour alone is invisible in monochrome and
 *    silent to a screen reader.
 *
 * Each of those is asserted as a distinct state, not as an absence.
 */

import { describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { renderInRouter } from "@/test/render";

import { JobCard } from "./JobCard";
import { jobSummary, unstatedJobSummary } from "./msw";

async function renderCard(job = jobSummary({ id: "example-job" }), props = {}) {
  const onPrepare = vi.fn();
  const onShortlist = vi.fn();
  const onSkip = vi.fn();
  await renderInRouter(
    <JobCard
      job={job}
      onPrepare={onPrepare}
      onShortlist={onShortlist}
      onSkip={onSkip}
      {...props}
    />,
  );
  return { onPrepare, onShortlist, onSkip };
}

describe("job card — what it says", () => {
  it("shows the title, the company and location with employment type", async () => {
    await renderCard();
    expect(screen.getByRole("heading", { name: "Senior Backend Engineer" })).toBeInTheDocument();
    expect(screen.getByText("Example Labs")).toBeInTheDocument();
    // Location and employment type are one fact about the posting, so
    // they read as one line.
    expect(screen.getByText("Cairo, Egypt · Full time")).toBeInTheDocument();
  });

  it("says 'not stated' when the posting published no salary", async () => {
    await renderCard(unstatedJobSummary());
    // A zero here would be a claim that the posting quoted nothing.
    expect(screen.getByText("Salary not stated")).toBeInTheDocument();
    expect(screen.queryByText(/0 – 0/)).not.toBeInTheDocument();
  });

  it("shows a stated salary as a range with its currency", async () => {
    await renderCard();
    expect(screen.getByText("90,000 – 110,000 USD per year")).toBeInTheDocument();
  });

  it("distinguishes an unscored posting from a zero fit score", async () => {
    await renderCard(unstatedJobSummary());
    expect(screen.getByText("Not scored yet")).toBeInTheDocument();
    expect(screen.queryByText("0% fit")).not.toBeInTheDocument();
  });

  it("shows a measured zero as a measurement", async () => {
    await renderCard(jobSummary({ id: "zero", fit_score: 0, salary: null }));
    // 0 is a real score: nothing in the CV matched.
    expect(screen.getByText("0% fit")).toBeInTheDocument();
  });

  it("marks strengths with a glyph and a word, not a glyph alone", async () => {
    await renderCard();
    const strengths = screen.getByRole("list", { name: /strengths/i });
    const items = within(strengths).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "✓ Strength: Python",
      "✓ Strength: PostgreSQL",
    ]);
  });

  it("marks gaps as warnings that name what is missing", async () => {
    await renderCard();
    const gaps = screen.getByRole("list", { name: /potential gaps/i });
    expect(within(gaps).getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      "⚠ Gap: Kubernetes",
    ]);
  });

  it("says a posting has no stored strengths and no stored gaps rather than rendering empty lists", async () => {
    await renderCard(unstatedJobSummary());
    expect(screen.getByText("No fit analysis stored for this posting yet.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: /strengths/i })).not.toBeInTheDocument();
  });
});

describe("job card — status", () => {
  it("labels the status in words alongside the badge tone", async () => {
    await renderCard();
    expect(screen.getByText("New")).toBeInTheDocument();
  });

  it("names a status the state model does not know, instead of guessing a phase", async () => {
    // A new backend status must render as itself. Rendering it "New"
    // would assert the candidate has not looked at it yet.
    await renderCard(jobSummary({ id: "odd", status: "TELEPORTED" }));
    expect(screen.getByText("Teleported")).toBeInTheDocument();
    expect(screen.queryByText("New")).not.toBeInTheDocument();
  });
});

describe("job card — actions", () => {
  it("offers view, prepare and shortlist on a new posting", async () => {
    const user = userEvent.setup();
    const { onPrepare, onShortlist } = await renderCard();

    await user.click(screen.getByRole("link", { name: "View job" }));
    await user.click(screen.getByRole("button", { name: /prepare application/i }));
    await user.click(screen.getByRole("button", { name: /shortlist/i }));

    expect(onPrepare).toHaveBeenCalledWith(expect.objectContaining({ id: "example-job" }));
    expect(onShortlist).toHaveBeenCalledWith(expect.objectContaining({ id: "example-job" }));
  });

  it("links the view action at this posting's own route", async () => {
    await renderCard(jobSummary({ id: "quiet-harbor" }));
    expect(screen.getByRole("link", { name: "View job" })).toHaveAttribute(
      "href",
      "/jobs/quiet-harbor",
    );
  });

  it("offers removing the shortlist on a shortlisted posting, and never offers adding it twice", async () => {
    await renderCard(jobSummary({ id: "example-job", status: "SHORTLISTED" }));
    // Preparing is still offered: shortlisting is what a candidate
    // shortlists *in order to* prepare. Shortlisting again is not.
    expect(screen.getByRole("button", { name: /prepare application/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /remove from shortlist/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^shortlist$/i })).not.toBeInTheDocument();
  });

  it("disables every action while one is in flight, so a double click cannot double-apply", async () => {
    await renderCard(jobSummary({ id: "example-job" }), { busy: true });
    expect(screen.getByRole("button", { name: /prepare application/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /shortlist/i })).toBeDisabled();
  });
});

describe("job card — accessibility", () => {
  it("labels the strength and gap lists so a screen reader can find them", async () => {
    await renderCard();
    expect(screen.getByRole("list", { name: /strengths/i })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: /potential gaps/i })).toBeInTheDocument();
  });

  it("is reachable by keyboard: every action is a real button or link", async () => {
    await renderCard();
    const actions = screen.getAllByRole("button");
    expect(actions.length).toBeGreaterThan(0);
    for (const action of actions) {
      // A div with a click handler would have no role and no focus.
      expect(action.tagName).toBe("BUTTON");
    }
  });

  it("gives each action a name that says what it does to this posting", async () => {
    await renderCard(jobSummary({ id: "example-job" }));
    expect(
      screen.getByRole("button", { name: "Skip Senior Backend Engineer at Example Labs" }),
    ).toBeInTheDocument();
  });
});
