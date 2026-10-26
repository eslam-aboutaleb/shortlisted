import { expect, test } from "@playwright/test";

test("fixture_mode_is_explicit_and_deterministic", async ({ page }, info) => {
  await page.addInitScript(() => localStorage.setItem("job-agent.msw", "on"));
  await page.goto("/jobs");
  await expect(page.getByTestId("test-fixture-marker")).toHaveText("Test fixture");
  await expect(page.getByText("Senior Backend Engineer", { exact: true })).toBeVisible();
  const jobs = await page.evaluate(async () => {
    const response = await fetch("/api/jobs");
    return response.json() as Promise<{ items: { id: string }[] }>;
  });
  expect(jobs.items.map((job) => job.id)).toEqual(["example-job", "quiet-harbor"]);
  await page.reload();
  await expect(page.getByTestId("test-fixture-marker")).toBeVisible();
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByTestId("test-fixture-marker")).toBeVisible();
    await page.screenshot({ path: info.outputPath(`test-fixture-${width}.png`) });
  }
});
