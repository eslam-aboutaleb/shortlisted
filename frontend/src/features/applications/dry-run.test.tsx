/**
 * The dry run on the review screen (spec §41, §43).
 *
 * A dry run fills the form, screenshots the review page and never clicks
 * submit, so what this screen has to do with one is show it — and refuse the
 * one thing it must refuse. Three things are asserted here:
 *
 *  1. the run's own word about itself (`dry_run`) drives an evidence
 *     panel, so the candidate reads the screenshots *before* the real run;
 *  2. the panel reuses the browser flow's `RunEvidence`, which is why the
 *     evidence is one rendering rather than two;
 *  3. Submit stays shut, and says why: a dry run's status has no step into
 *     a submission, so the refusal is the lifecycle's own words, not a
 *     generic "not ready".
 */

import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";

import { server } from "@/test/server";

import { applicationDetail, reviewHandlers, reviewPlan } from "./msw";
import { renderAt, waitForRoute } from "./test-render";

/** Everything the plan needs, plus the answers the candidate gave. */
function dryHandlers(recorded?: Parameters<typeof reviewHandlers>[0]["recorded"]) {
  return reviewHandlers({
    detail: applicationDetail({
      status: "DRY_RUN_COMPLETED",
      dry_run: true,
      plan: reviewPlan(),
      screenshots: ["https://example.com/dry-review.png"],
    }),
    recorded,
  });
}

describe("a dry run on the review screen", () => {
  it("shows the screenshots the run captured, and says nothing was sent", async () => {
    server.use(...dryHandlers());

    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    const evidence = await screen.findByRole("region", { name: /dry run evidence/i });
    expect(evidence).toHaveTextContent(/nothing has been sent to the employer/i);
    // The same evidence component the browser flow renders, so the
    // screenshots a candidate reviews are the run's and not a copy.
    expect(
      within(evidence).getByRole("link", { name: /screenshot of the application form/i }),
    ).toHaveAttribute("href", "https://example.com/dry-review.png");
    expect(evidence).toHaveTextContent(/retry to run it for real/i);
  });

  it("refuses the submit, and refuses it with the lifecycle's own reason", async () => {
    server.use(...dryHandlers());

    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    // Not ready, even though nothing else is missing: the checklist passes,
    // the EEO disposition is the candidate's, and the refusal is the status
    // alone - the status a dry run rests in has no step into a submission.
    const submit = await screen.findByRole("button", { name: /submit/i });
    expect(submit).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent(/dry run completed/i);
    expect(screen.getByRole("alert")).toHaveTextContent(
      /no step from here into a submission/i,
    );
  });

  it("offers the retry the transition table allows from a dry run", async () => {
    server.use(...dryHandlers());

    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    // `RETRY` is the dry run's one edge out, so it is offered; `SKIP` and
    // `FAIL` are refused, because a dry run that worked was neither.
    expect(await screen.findByRole("button", { name: /retry/i })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /skip/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /fail/i })).not.toBeInTheDocument();
  });

  it("offers no evidence panel to an ordinary run", async () => {
    server.use(...reviewHandlers({ detail: applicationDetail({ plan: reviewPlan() }) }));

    renderAt("/applications/app-1/review");
    await waitForRoute(/Senior Backend Engineer/i);

    expect(
      screen.queryByRole("region", { name: /dry run evidence/i }),
    ).not.toBeInTheDocument();
  });
});
