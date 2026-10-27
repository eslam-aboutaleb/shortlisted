import { test, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import AxeBuilder from "@axe-core/playwright";

test("fresh employer evidence recalculates residence policy across countries", async ({
  page,
}, info) => {
  execFileSync(
    resolve("../backend/.venv/bin/python"),
    ["-m", "tests.fixtures.remote_job_seed"],
    {
      cwd: resolve(".."),
      env: { ...process.env, PYTHONPATH: `${resolve("../backend")}:${resolve("..")}` },
      encoding: "utf8",
    },
  );
  await page.goto("/jobs?search=ResidenceFixture&eligibility_country=EG");
  for (const id of ["E02", "E03", "E04", "E08", "E10"]) {
    await expect(
      page.getByRole("heading", { name: `${id} ResidenceFixture`, exact: true }),
    ).toBeVisible();
  }
  for (const id of ["E01", "E07"]) {
    await expect(
      page.getByRole("heading", { name: `${id} ResidenceFixture`, exact: true }),
    ).toHaveCount(0);
  }
  const e04 = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "E04 ResidenceFixture", exact: true }),
  });
  await expect(e04).toContainText("Requires verification");
  const e02 = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "E02 ResidenceFixture", exact: true }),
  });
  await e02.getByText("Residence: Verified eligible", { exact: false }).click();
  await expect(e02.getByRole("blockquote")).toContainText("Anywhere worldwide, remote");
  await expect(
    e02.getByRole("link", { name: "Employer posting evidence" }),
  ).toHaveAttribute("href", "http://127.0.0.1:18931/greenhouse/apply");
  await expect(e02).toContainText("remote_fixture");
  await expect(e02).not.toContainText("$0");
  await page.getByText("Advanced salary comparison", { exact: true }).click();
  await page
    .getByLabel("Residence evidence policy", { exact: true })
    .selectOption("STRICT_VERIFIED");
  await expect(
    page.getByRole("heading", { name: "E04 ResidenceFixture", exact: true }),
  ).toHaveCount(0);
  await page.getByLabel("Residence country (ISO code)", { exact: true }).fill("DE");
  await expect(
    page.getByRole("heading", { name: "E07 ResidenceFixture", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "E10 ResidenceFixture", exact: true }),
  ).toHaveCount(0);
  await page.reload();
  await expect(page.getByLabel("Residence country (ISO code)")).toHaveValue("DE");
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await page.screenshot({
      path: info.outputPath(`residence-${width}.png`),
      fullPage: true,
    });
  }
});
