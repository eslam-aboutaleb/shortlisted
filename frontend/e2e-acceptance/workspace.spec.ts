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
