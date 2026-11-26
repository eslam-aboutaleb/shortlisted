import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

test("resume history reads persisted versions and unavailable source administration stays hidden", async ({
  page,
}, info) => {
  await page.request.post("/api/connections/cv_parser/configure", {
    data: { enabled: true },
  });
  const seeded = JSON.parse(
    execFileSync(
      resolve("../backend/.venv/bin/python"),
      ["-m", "tests.fixtures.selected_cv_probe_seed"],
      {
        cwd: resolve(".."),
        encoding: "utf8",
        env: { ...process.env, PYTHONPATH: `${resolve("../backend")}:${resolve("..")}` },
      },
    ),
  ) as { resume_id: string; filename: string };
  const filename = seeded.filename;
  const original = { id: seeded.resume_id };
  let variantId: string | undefined;
  try {
    await page.goto("/resumes");
    const sourceButton = page.getByRole("button", {
      name: `View version history for ${filename}`,
    });
    const row = page.getByRole("listitem").filter({ has: sourceButton });
    await row
      .getByRole("textbox", { name: "New version name" })
      .fill("Contract backend focus");
    const creation = page.waitForResponse(
      (item) =>
        item.request().method() === "POST" &&
        item.url().endsWith(`/api/resumes/${original.id}/versions`),
    );
    await row.getByRole("button", { name: "Create version", exact: true }).click();
    const created = await creation;
    expect(created.status()).toBe(201);
    variantId = ((await created.json()) as { id: string }).id;
    const response = page.waitForResponse(
      (item) =>
        item.request().method() === "GET" &&
        item.url().endsWith(`/api/resumes/${original.id}/versions`),
    );
    await page
      .getByRole("button", { name: `View version history for ${filename}` })
      .click();
    const persisted = (await (await response).json()) as {
      id: string;
      parent_resume_id: string | null;
      selectable: boolean;
      artifact_available: boolean;
    }[];
    expect(persisted.map((item) => item.id)).toEqual([original.id, variantId]);
    expect(persisted[1]?.parent_resume_id).toBe(original.id);
    expect(persisted.every((item) => item.selectable && item.artifact_available)).toBe(
      true,
    );
    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByText("Contract backend focus", { exact: true }),
    ).toBeVisible();
    await expect(dialog.getByRole("listitem")).toHaveCount(2);
    for (const width of [375, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await info.attach(`resume-history-${width}`, {
        body: await page.screenshot({
          path: info.outputPath(`resume-history-${width}.png`),
          fullPage: false,
        }),
        contentType: "image/png",
      });
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    }
    await page.reload();
    await page
      .getByRole("button", { name: `View version history for ${filename}` })
      .click();
    await expect(
      page.getByRole("dialog").getByText("Contract backend focus", { exact: true }),
    ).toBeVisible();
    const schema = (await (
      await page.request.get("http://127.0.0.1:18110/openapi.json")
    ).json()) as {
      paths: Record<string, unknown>;
    };
    expect(schema.paths["/api/sources"]).toBeUndefined();
    expect(
      (
        await page.request.post("/api/sources/fixture/compliance", {
          data: { allow: true },
        })
      ).status(),
    ).toBe(404);
  } finally {
    if (variantId) await page.request.delete(`/api/resumes/${variantId}`);
    await page.request.delete(`/api/resumes/${original.id}`);
  }
});
