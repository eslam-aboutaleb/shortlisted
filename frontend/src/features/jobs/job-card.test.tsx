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
 *    silent to a screen reader;
 *  - a dismissal rendered as a posting status claims the employer's
 *    posting moved when only the candidate's own decision did.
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
  const onNotInterested = vi.fn();
  const onRestoreInterest = vi.fn();
  await renderInRouter(
    <JobCard
      job={job}
      onPrepare={onPrepare}
      onShortlist={onShortlist}
      onNotInterested={onNotInterested}
      onRestoreInterest={onRestoreInterest}
      {...props}
    />,
  );
  return { onPrepare, onShortlist, onNotInterested, onRestoreInterest };
}

describe("job card — what it says", () => {
  it("shows the title, the company and location with employment type", async () => {
    await renderCard();
    expect(
      screen.getByRole("heading", { name: "Senior Backend Engineer" }),
    ).toBeInTheDocument();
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
    expect(
      within(gaps)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual(["⚠ Gap: Kubernetes"]);
  });

  it("says a posting has no stored strengths and no stored gaps rather than rendering empty lists", async () => {
    await renderCard(unstatedJobSummary());
    expect(
      screen.getByText("No fit analysis stored for this posting yet."),
    ).toBeInTheDocument();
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

  it("shows the shortlisted badge on a shortlisted posting", async () => {
    await renderCard(jobSummary({ id: "example-job", status: "SHORTLISTED" }));
    expect(screen.getByText("Shortlisted")).toBeInTheDocument();
  });
});

describe("job card — actions", () => {
  it("offers view, prepare and shortlist on a new posting", async () => {
    const user = userEvent.setup();
    const { onPrepare, onShortlist } = await renderCard();

    await user.click(screen.getByRole("link", { name: "View job" }));
    await user.click(screen.getByRole("button", { name: /prepare application/i }));
    await user.click(screen.getByRole("button", { name: /shortlist/i }));

    expect(onPrepare).toHaveBeenCalledWith(
      expect.objectContaining({ id: "example-job" }),
    );
    expect(onShortlist).toHaveBeenCalledWith(
      expect.objectContaining({ id: "example-job" }),
    );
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
    expect(
      screen.getByRole("button", { name: /prepare application/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /remove from shortlist/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^shortlist$/i }),
    ).not.toBeInTheDocument();
  });

  it("disables every action while one is in flight, so a double click cannot double-apply", async () => {
    await renderCard(jobSummary({ id: "example-job" }), { busy: true });
    expect(screen.getByRole("button", { name: /prepare application/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /shortlist/i })).toBeDisabled();
  });
});

describe("job card — the candidate's own decision", () => {
  it("names the not-interested action for this posting and calls back with it", async () => {
    const user = userEvent.setup();
    const { onNotInterested } = await renderCard();

    await user.click(
      screen.getByRole("button", {
        name: "Not interested in Senior Backend Engineer at Example Labs",
      }),
    );

    expect(onNotInterested).toHaveBeenCalledWith(
      expect.objectContaining({ id: "example-job" }),
    );
  });

  it("offers no restore before a decision was made", async () => {
    await renderCard();
    expect(screen.queryByRole("button", { name: /^restore /i })).not.toBeInTheDocument();
  });

  it("calls restore with the posting, which puts it back in the list", async () => {
    const user = userEvent.setup();
    const { onRestoreInterest } = await renderCard(
      jobSummary({
        id: "example-job",
        not_interested: {
          reason: "Hiring freeze",
          decided_at: "2026-10-15T09:00:00.000Z",
        },
      }),
    );

    await user.click(
      screen.getByRole("button", {
        name: "Restore Senior Backend Engineer at Example Labs",
      }),
    );

    expect(onRestoreInterest).toHaveBeenCalledWith(
      expect.objectContaining({ id: "example-job" }),
    );
  });

  it("says the decision in words, and quotes the reason the candidate gave", async () => {
    await renderCard(
      jobSummary({
        id: "example-job",
        not_interested: {
          reason: "Hiring freeze",
          decided_at: "2026-10-15T09:00:00.000Z",
        },
      }),
    );
    // The badge carries its label in words: a hue alone is invisible in
    // monochrome and silent to a screen reader.
    expect(screen.getByText("Not interested")).toBeInTheDocument();
    expect(
      screen.getByText("You marked this not interested: Hiring freeze."),
    ).toBeInTheDocument();
  });

  it("says the decision without a reason, without inventing one", async () => {
    await renderCard(
      jobSummary({
        id: "example-job",
        not_interested: { reason: null, decided_at: null },
      }),
    );
    expect(screen.getByText("Not interested")).toBeInTheDocument();
    expect(screen.getByText("You marked this not interested.")).toBeInTheDocument();
    expect(screen.queryByText(/You marked this not interested:/)).not.toBeInTheDocument();
  });

  it("says the decision is the server's to remember and can be undone", async () => {
    await renderCard(
      jobSummary({
        id: "example-job",
        not_interested: { reason: null, decided_at: null },
      }),
    );
    expect(
      screen.getByText(/the server remembers the decision across reloads/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/the posting itself is unchanged/i)).toBeInTheDocument();
    expect(screen.queryByText(/lasts until you reload/i)).not.toBeInTheDocument();
  });

  it("offers restore instead of not-interested once a decision was made", async () => {
    await renderCard(
      jobSummary({
        id: "example-job",
        not_interested: { reason: null, decided_at: null },
      }),
    );
    expect(
      screen.getByRole("button", {
        name: "Restore Senior Backend Engineer at Example Labs",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /not interested in/i }),
    ).not.toBeInTheDocument();
  });

  it("keeps the posting's own phase badge while the card is dismissed", async () => {
    // The employer's posting is unchanged by the candidate's decision,
    // so a shortlisted posting still reads as shortlisted.
    await renderCard(
      jobSummary({
        id: "example-job",
        status: "SHORTLISTED",
        not_interested: { reason: null, decided_at: null },
      }),
    );
    expect(screen.getByText("Shortlisted")).toBeInTheDocument();
    expect(screen.getByText("Not interested")).toBeInTheDocument();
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
      screen.getByRole("button", {
        name: "Not interested in Senior Backend Engineer at Example Labs",
      }),
    ).toBeInTheDocument();
  });
});

describe("job card — exclude company", () => {
  it("offers no exclude action unless the page wires one", async () => {
    await renderCard();
    expect(screen.queryByRole("button", { name: /Exclude .* from searches/ })).toBeNull();
  });

  it("names the company and reports the posting when pressed", async () => {
    const onExcludeCompany = vi.fn();
    const job = jobSummary({ id: "example-job" });
    await renderCard(job, { onExcludeCompany });
    await userEvent.click(
      screen.getByRole("button", { name: "Exclude Example Labs from searches" }),
    );
    expect(onExcludeCompany).toHaveBeenCalledWith(job);
  });
});
