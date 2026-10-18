import { expect, test } from "@playwright/test";

// Real HTTP and SQL with a scripted provider and synthetic source. This does
// not certify live providers, automatic submission, or arbitrary employer sites.
test("search and prepare share persisted receipts across reload on desktop and phone", async ({
  page,
}, info) => {
  await page.goto("/workspace");
  await page.getByRole("button", { name: "New conversation" }).click();
  const input = page.getByRole("textbox", { name: "Message the assistant" });
  await input.fill("Find Python roles and prepare one for review");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.getByText(/Fixture run finished/)).toBeVisible();
  const details = page.getByText("Execution receipts (2)");
  await expect(details).toBeVisible();
  await details.click();
  const searchReceipt = page.locator("pre").filter({ hasText: '"matches_found"' });
  await expect(searchReceipt).toContainText('"matches_found": 1');
  await expect(page.locator("pre").filter({ hasText: '"application_id"' })).toContainText(
    '"submitted": false',
  );
  const calls = await page.evaluate(async () => {
    const threads = (await fetch("/api/assistant/threads").then((response) =>
      response.json(),
    )) as { id: string }[];
    const messages = (await fetch(
      `/api/assistant/threads/${threads[0]!.id}/messages`,
    ).then((response) => response.json())) as { tool_calls: { call_id: string }[] }[];
    return messages.flatMap((message) => message.tool_calls.map((call) => call.call_id));
  });
  expect(calls).toHaveLength(2);
  await page.getByRole("button", { name: "Inspect role", exact: true }).click();
  const jobDialog = page.getByRole("dialog");
  await jobDialog
    .getByRole("combobox", { name: "Eligibility country" })
    .selectOption("EG");
  await jobDialog
    .getByRole("button", { name: "Refresh listing evidence", exact: true })
    .click();
  await expect(
    jobDialog.getByText("Geographic hiring: confirmed · EG", { exact: true }),
  ).toBeVisible();
  await expect(jobDialog.getByText(/Work authorization: unknown/)).toBeVisible();
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByText(/Fixture run finished/)).toBeVisible();
  await expect(page.getByText("Execution receipts (2)")).toBeVisible();
  await expect(page.getByRole("article", { name: "user message" })).toHaveCount(1);
  await page.screenshot({
    path: info.outputPath("workspace-desktop.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "Capabilities", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(input).toBeVisible();
  const hasOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(hasOverflow).toBe(false);
  await page.screenshot({ path: info.outputPath("workspace-phone.png"), fullPage: true });
});

test("a saved campaign can be searched, paused and cancelled across reload", async ({
  page,
}) => {
  await page.goto("/workspace");
  await page.getByRole("button", { name: "New conversation" }).click();
  const panel = page.getByRole("region", { name: "Saved search campaigns" });
  await panel.locator("summary").click();
  await panel.getByRole("textbox", { name: "Role keywords" }).fill("Python");
  await panel.getByRole("combobox", { name: "Eligibility country" }).selectOption("EG");
  await panel.getByRole("checkbox", { name: "Remote only" }).check();
  const response = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/campaigns") && response.request().method() === "POST",
  );
  await panel.getByRole("button", { name: "Save campaign" }).click();
  const campaign = (await (await response).json()) as {
    id: string;
    eligibility_country: string;
    preferences: { workplace_types: string[] };
  };
  expect(campaign.eligibility_country).toBe("EG");
  expect(campaign.preferences.workplace_types).toEqual(["REMOTE"]);
  const row = panel.getByRole("listitem").filter({ hasText: "Python · ACTIVE" }).first();
  await row.getByRole("button", { name: "Search Python", exact: true }).click();
  await expect(page.getByText("Execution receipts (1)")).toBeVisible();
  await page.getByText("Execution receipts (1)").click();
  await expect(page.locator("pre").filter({ hasText: '"matches_found"' })).toContainText(
    campaign.id,
  );
  await row.getByRole("button", { name: "Pause Python", exact: true }).click();
  await expect(panel.getByText("Python · PAUSED").first()).toBeVisible();
  await page.reload();
  await panel.locator("summary").click();
  const paused = panel
    .getByRole("listitem")
    .filter({ hasText: "Python · PAUSED" })
    .first();
  await expect(
    paused.getByRole("button", { name: "Search Python", exact: true }),
  ).toBeDisabled();
  await paused.getByRole("button", { name: "Cancel Python", exact: true }).click();
  await expect(panel.getByText("Python · CANCELLED").first()).toBeVisible();
  const cancelled = panel
    .getByRole("listitem")
    .filter({ hasText: "Python · CANCELLED" })
    .first();
  await expect(cancelled.getByRole("button")).toHaveCount(0);
});

test("typed remote search shows geographic evidence without inventing personal fit", async ({
  page,
}) => {
  await page.goto("/workspace");
  await page.getByRole("button", { name: "New conversation" }).click();
  await page
    .getByRole("textbox", { name: "Message the assistant" })
    .fill("Find remote Python roles accepting Egypt");
  const response = page.waitForResponse(
    (response) =>
      response.url().endsWith("/messages") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Send message" }).click();
  const reply = (await (await response).json()) as {
    tool_calls: {
      tool_name: string;
      output_result: {
        jobs: { id: string }[];
        query_plan: { requested: { locations: null; eligibility_country: string } };
      };
    }[];
  };
  expect(reply.tool_calls.map((call) => call.tool_name)).toEqual(["search_jobs"]);
  expect(reply.tool_calls[0]!.output_result.query_plan.requested.locations).toBeNull();
  expect(
    reply.tool_calls[0]!.output_result.query_plan.requested.eligibility_country,
  ).toBe("EG");
  await expect(page.getByText(/Geographic hiring: confirmed/)).toBeVisible();
  await expect(
    page.getByText("Personal fit has not been scored", { exact: true }),
  ).toBeVisible();
  const id = reply.tool_calls[0]!.output_result.jobs[0]!.id;
  const saved = await page.request.get(`/api/jobs/${id}`);
  const detail = (await saved.json()) as {
    listing_evidence: {
      geographic_eligibility: { state: string; work_authorization: string };
    };
    search_review: { checks: { fit: string } };
  };
  expect(detail.listing_evidence.geographic_eligibility.state).toBe("confirmed");
  expect(detail.listing_evidence.geographic_eligibility.work_authorization).toBe(
    "unknown",
  );
  expect(detail.search_review.checks.fit).toBe("unscored");
  await page.getByRole("button", { name: "Inspect role", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Eligibility country" })).toHaveValue(
    "EG",
  );
  const refreshed = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/jobs/${id}/refresh`) &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Refresh listing evidence" }).click();
  const refreshResponse = await refreshed;
  expect(refreshResponse.request().postDataJSON()).toEqual({ eligibility_country: "EG" });
  const refreshedDetail = (await refreshResponse.json()) as Pick<
    typeof detail,
    "listing_evidence"
  >;
  expect(refreshedDetail.listing_evidence.geographic_eligibility.state).toBe("confirmed");
});
