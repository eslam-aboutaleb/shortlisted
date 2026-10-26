import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";

test("currency/cadence filtering uses real salary evidence and preserves unknown FX", async ({
  page,
}, info) => {
  execFileSync(
    resolve("../backend/.venv/bin/python"),
    ["-m", "tests.fixtures.salary_job_seed"],
    {
      cwd: resolve(".."),
      env: { ...process.env, PYTHONPATH: resolve("../backend") },
      encoding: "utf8",
    },
  );
  await page.goto(
    "/jobs?search=SalaryFixture&salary_amount=3000&salary_currency=USD&salary_period=MONTH",
  );
  await expect(
    page.getByRole("heading", { name: "S1 annual pass", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "S5 high pass", exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "S2 below", exact: true })).toHaveCount(
    0,
  );
  await expect(
    page.getByRole("heading", { name: "S4 EGP below", exact: true }),
  ).toHaveCount(0);
  const possible = page
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { name: "S3 possible", exact: true }) });
  await expect(possible).toContainText("Possibly matches minimum");
  const unknown = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "S7 FX unavailable", exact: true }),
  });
  await expect(unknown).toContainText("FX not verified");
  await expect(
    page.getByRole("heading", { name: "S6 undisclosed", exact: true }),
  ).toBeVisible();
  const salary = page.getByLabel("Minimum pay (month)");
  await expect(salary).toHaveValue("3000");
  await page
    .getByRole("heading", { name: "S1 annual pass", exact: true })
    .getByRole("link")
    .click();
  await page.goBack();
  await expect(salary).toHaveValue("3000");
  await expect(page.getByLabel("Salary currency")).toHaveValue("USD");
  await salary.fill("-1");
  await expect(
    page.getByRole("alert").filter({ hasText: "Enter a non-negative amount" }),
  ).toBeVisible();
  await expect(salary).toHaveAttribute("aria-invalid", "true");
  await salary.fill("3000");
  await page.getByText("Advanced salary comparison", { exact: true }).click();
  await page.getByLabel("Unknown salary", { exact: true }).selectOption("EXCLUDE");
  await expect(
    page.getByRole("heading", { name: "S6 undisclosed", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "S7 FX unavailable", exact: true }),
  ).toHaveCount(0);
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.screenshot({
      path: info.outputPath(`salary-${width}.png`),
      fullPage: true,
    });
  }
});
