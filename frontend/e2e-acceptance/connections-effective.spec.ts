import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import type { SearchSettings } from "@/lib/api";

type Observations = { search_calls: number; listing_calls: number };
type Runs = { items: { run_key: string; status: string }[] };

test("Search disable survives reload and blocks real discovery; basic parser health grants no workflow", async ({
  page,
}, info) => {
  await page.request.post("/api/connections/search/configure", {
    data: { enabled: true },
  });
  const settings = (await (
    await page.request.get("/api/settings")
  ).json()) as SearchSettings & { version: number };
  await page.request.put("/api/settings", {
    data: { ...settings, included_roles: ["Python"] },
  });
  try {
    await page.goto("/connections");
    const search = page.getByRole("region", { name: "Search", exact: true });
    await search.getByRole("button", { name: "Disable", exact: true }).click();
    await expect(search).toContainText("Disabled for your account");
    await page.reload();
    await expect(
      search.getByRole("button", { name: "Enable", exact: true }),
    ).toBeVisible();
    const before = (await (
      await page.request.get("/api/acceptance/source-observations")
    ).json()) as Observations;
    const denied = await page.request.post("/api/search", {
      data: { idempotency_key: `denied-${Date.now()}` },
    });
    expect(denied.status()).toBe(409);
    expect(((await denied.json()) as { code: string }).code).toBe("USER_DISABLED");
    expect(
      await (await page.request.get("/api/acceptance/source-observations")).json(),
    ).toEqual(before);
    await search.getByRole("button", { name: "Enable", exact: true }).click();
    const key = `enabled-${Date.now()}`;
    expect(
      (
        await page.request.post("/api/search", { data: { idempotency_key: key } })
      ).status(),
    ).toBe(202);
    await expect
      .poll(async () => {
        const data = (await (
          await page.request.get("/api/discovery/runs")
        ).json()) as Runs;
        return data.items.find((item: { run_key: string }) => item.run_key === key)
          ?.status;
      })
      .toBe("COMPLETED");
    const after = (await (
      await page.request.get("/api/acceptance/source-observations")
    ).json()) as Observations;
    expect(after.search_calls).toBeGreaterThan(before.search_calls);
    await page.request.post("/api/connections/cv_parser/configure", {
      data: { enabled: true },
    });
    await page.reload();
    const parser = page.getByRole("region", { name: "Cv Parser", exact: true });
    await parser.getByRole("button", { name: "Test Diagnostic" }).click();
    await expect(parser).toContainText("PDF parser read a generated one-page fixture");
    await expect(parser).toContainText("Workflow unverified");
    await expect(parser).toContainText("No verified scopes");
    const voice = page.getByRole("region", { name: "Voice", exact: true });
    await expect(voice).toContainText("Setup unavailable");
    await expect(
      voice.getByRole("button", { name: "Enable", exact: true }),
    ).toBeDisabled();
    for (const width of [375, 834, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => window.scrollTo(0, 0));
      await info.attach(`connections-${width}`, {
        body: await page.screenshot({
          path: info.outputPath(`connections-${width}.png`),
          fullPage: true,
        }),
        contentType: "image/png",
      });
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    }
  } finally {
    const latest = (await (await page.request.get("/api/settings")).json()) as {
      version: number;
    };
    await page.request.put("/api/settings", {
      data: { ...settings, version: latest.version },
    });
    await page.request.post("/api/connections/search/configure", {
      data: { enabled: true },
    });
  }
});
