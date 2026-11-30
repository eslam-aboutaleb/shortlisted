import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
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

test("Browser and parser disable persists and blocks real API actions", async ({
  page,
}) => {
  const seeded = JSON.parse(
    execFileSync(
      resolve("../backend/.venv/bin/python"),
      ["-m", "tests.fixtures.browser_capability_seed"],
      {
        cwd: resolve(".."),
        encoding: "utf8",
        env: { ...process.env, PYTHONPATH: `${resolve("../backend")}:${resolve("..")}` },
      },
    ),
  ) as { job_id: string };
  await page.request.post("/api/connections/browser/configure", {
    data: { enabled: true },
  });
  await page.request.post("/api/connections/cv_parser/configure", {
    data: { enabled: true },
  });
  try {
    await page.goto("/connections");
    for (const name of ["Browser", "Cv Parser"]) {
      await page
        .getByRole("region", { name, exact: true })
        .getByRole("button", { name: "Disable", exact: true })
        .click();
      await expect(page.getByRole("region", { name, exact: true })).toContainText(
        "Disabled for your account",
      );
    }
    await page.reload();
    for (const name of ["Browser", "Cv Parser"]) {
      await expect(
        page
          .getByRole("region", { name, exact: true })
          .getByRole("button", { name: "Enable", exact: true }),
      ).toBeVisible();
    }
    const eventsBefore: unknown = await (
      await page.request.get("http://127.0.0.1:18931/recorded-events")
    ).json();
    const prepared = await page.request.post("/api/applications/prepare", {
      data: {
        job_id: seeded.job_id,
        mode: "FILL_ONLY",
        idempotency_key: `disabled-browser-${Date.now()}`,
      },
    });
    expect(prepared.status()).toBe(403);
    expect(((await prepared.json()) as { rule: string }).rule).toBe("USER_DISABLED");
    expect(
      await (await page.request.get("http://127.0.0.1:18931/recorded-events")).json(),
    ).toEqual(eventsBefore);
    const before: unknown = await (await page.request.get("/api/resumes")).json();
    const uploaded = await page.request.post("/api/resumes", {
      multipart: {
        file: {
          name: "revoked-fixture.txt",
          mimeType: "text/plain",
          buffer: Buffer.from(
            "Fixture Candidate\nPython Engineer\nSynthetic fixture only.",
          ),
        },
      },
    });
    expect(uploaded.status()).toBe(403);
    expect(((await uploaded.json()) as { rule: string }).rule).toBe("USER_DISABLED");
    expect(await (await page.request.get("/api/resumes")).json()).toEqual(before);
  } finally {
    for (const service of ["browser", "cv_parser"]) {
      await page.request.post(`/api/connections/${service}/configure`, {
        data: { enabled: true },
      });
    }
  }
});

test("selected CV functional test reparses owned encrypted bytes, records provenance and grants no scopes", async ({
  page,
}, info) => {
  const root = resolve(import.meta.dirname, "../..");
  const seeded = JSON.parse(
    execFileSync(
      resolve(root, "backend/.venv/bin/python"),
      ["-m", "tests.fixtures.selected_cv_probe_seed"],
      {
        cwd: root,
        encoding: "utf8",
        env: { ...process.env, PYTHONPATH: `${root}/backend:${root}` },
      },
    ),
  ) as { resume_id: string; filename: string; foreign_id: string };
  await page.request.post("/api/connections/cv_parser/configure", {
    data: { enabled: true },
  });
  await page.goto("/connections");
  const parser = page.getByRole("region", { name: "Cv Parser", exact: true });
  await parser.getByRole("button", { name: "Test selected CV", exact: true }).click();
  await parser
    .getByRole("combobox", { name: "CV to test", exact: true })
    .selectOption(seeded.resume_id);
  await parser
    .getByRole("textbox", { name: "Fields to corroborate", exact: false })
    .fill("Fixture Candidate\nPython Engineer");
  await parser.getByRole("button", { name: "Run CV test", exact: true }).click();
  await expect(parser.getByRole("status")).toContainText(
    "all supplied fields were corroborated",
  );
  await expect(parser.getByRole("status")).toContainText("Selected document only");
  await expect(parser).toContainText("Workflow unverified");
  await expect(parser).toContainText("No verified scopes");
  await info.attach("cv-probe-confirmed", {
    body: await page.screenshot({
      path: info.outputPath("cv-probe-confirmed.png"),
      fullPage: true,
    }),
    contentType: "image/png",
  });
  const connections = (await (await page.request.get("/api/connections")).json()) as {
    service_type: string;
    metadata: Record<string, string>;
    scopes: string[];
    operational: boolean;
  }[];
  const observed = connections.find((cap) => cap.service_type === "cv_parser")!;
  expect(observed.metadata.probe_type).toBe("functional");
  expect(observed.metadata.provenance).toBe("candidate_selected_document");
  expect(observed.scopes).toEqual([]);
  expect(observed.operational).toBe(false);
  expect(JSON.stringify(observed)).not.toContain("Fixture Candidate");
  const forbidden = await page.request.post(
    "/api/connections/cv_parser/functional-test",
    { data: { resume_id: seeded.foreign_id, expected_fields: ["Fixture Candidate"] } },
  );
  expect(forbidden.status()).toBe(404);
  const mismatch = await page.request.post("/api/connections/cv_parser/functional-test", {
    data: {
      resume_id: seeded.resume_id,
      expected_fields: ["Uncorroborated sensitive claim"],
    },
  });
  expect(((await mismatch.json()) as { success: boolean }).success).toBe(false);
  await page.reload();
  await expect(parser).toContainText("Degraded");
  await expect(parser).toContainText("could not corroborate");
  for (const width of [375, 834, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await info.attach(`cv-probe-${width}`, {
      body: await page.screenshot({
        path: info.outputPath(`cv-probe-${width}.png`),
        fullPage: true,
      }),
      contentType: "image/png",
    });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
});

test("browser basic health and fixture form proof never grant live ATS scopes; failed form proof is degraded", async ({
  page,
}, info) => {
  await page.request.post("/api/connections/browser/configure", {
    data: { enabled: true },
  });
  await page.request.post("/api/acceptance/browser-probe/failure/false");
  try {
    await page.goto("/connections");
    const browser = page.getByRole("region", { name: "Browser", exact: true });
    await browser.getByRole("button", { name: "Test Diagnostic", exact: true }).click();
    await expect(browser).toContainText("An isolated browser launched");
    await expect(browser).toContainText("Workflow unverified");
    await expect(browser).toContainText("No verified scopes");
    const good = page.waitForResponse((r) =>
      r.url().endsWith("/connections/browser/functional-test"),
    );
    await browser.getByRole("button", { name: "Test fixture form", exact: true }).click();
    const proof = (await (await good).json()) as {
      success: boolean;
      filled_fields: number;
      submission_attempts: number;
      external_requests: number;
    };
    expect(proof.success).toBe(true);
    expect(proof.filled_fields).toBe(2);
    expect(proof.submission_attempts).toBe(0);
    expect(proof.external_requests).toBe(0);
    await expect(browser).toContainText("Test provider");
    await expect(browser).toContainText("Fixture only · No employer permissions granted");
    await expect(browser).toContainText("Submission attempts: 0");
    await expect(browser).toContainText("No verified scopes");
    await info.attach("browser-fixture-confirmed", {
      body: await page.screenshot({
        path: info.outputPath("browser-fixture-confirmed.png"),
        fullPage: true,
      }),
      contentType: "image/png",
    });
    await page.request.post("/api/acceptance/browser-probe/failure/true");
    await browser.getByRole("button", { name: "Test fixture form", exact: true }).click();
    // The failing probe still launches a real browser and inspects the
    // fixture before it gives up, which takes well past the five second
    // default in this sandbox; the assertion itself is unchanged.
    await expect(browser).toContainText(
      "Local fixture form inspection/fill test failed",
      {
        timeout: 45_000,
      },
    );
    await expect(browser).toContainText("Degraded");
    await page.reload();
    await expect(browser).toContainText("Degraded");
    await expect(browser).toContainText("No verified scopes");
    const cap = (
      (await (await page.request.get("/api/connections")).json()) as {
        service_type: string;
        scopes: string[];
        operational: boolean;
        metadata: { test_only: boolean };
      }[]
    ).find((c) => c.service_type === "browser")!;
    expect(cap.operational).toBe(false);
    expect(cap.scopes).toEqual([]);
    expect(cap.metadata.test_only).toBe(true);
    for (const width of [375, 834, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await info.attach(`browser-fixture-${width}`, {
        body: await page.screenshot({
          path: info.outputPath(`browser-fixture-${width}.png`),
          fullPage: true,
        }),
        contentType: "image/png",
      });
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    }
  } finally {
    await page.request.post("/api/acceptance/browser-probe/failure/false");
  }
});

test("Provider restrictions survive reload and prevent real source calls", async ({
  page,
}, info) => {
  await page.request.post("/api/connections/search/configure", {
    data: { enabled: true },
  });
  const providers = (await (
    await page.request.get("/api/connections/search/providers")
  ).json()) as { provider_id: string; revision: number }[];
  expect(providers).toHaveLength(1);
  const provider = providers[0]!;
  try {
    await page.goto("/connections");
    const controls = page.getByRole("region", { name: "Search provider controls" });
    await controls
      .getByRole("button", { name: `Disable provider ${provider.provider_id}` })
      .click();
    await expect(controls).toContainText("Disabled for your account");
    await page.reload();
    await expect(
      controls.getByRole("button", { name: `Enable provider ${provider.provider_id}` }),
    ).toBeVisible();
    const before: unknown = await (
      await page.request.get("/api/acceptance/source-observations")
    ).json();
    const denied = await page.request.post("/api/search", {
      data: { idempotency_key: `provider-restricted-${Date.now()}` },
    });
    expect(denied.status()).toBe(409);
    expect(((await denied.json()) as { code: string }).code).toBe("PROVIDER_DISABLED");
    expect(
      await (await page.request.get("/api/acceptance/source-observations")).json(),
    ).toEqual(before);
    await controls
      .getByRole("button", { name: `Enable provider ${provider.provider_id}` })
      .click();
    await expect(controls.getByRole("checkbox", { name: "Search jobs" })).toBeChecked();
    await controls.getByRole("checkbox", { name: "Search jobs" }).uncheck();
    await expect(
      controls.getByRole("checkbox", { name: "Search jobs" }),
    ).not.toBeChecked();
    await expect(controls.getByRole("checkbox", { name: "Search jobs" })).toBeEnabled();
    await page.reload();
    await expect(
      controls.getByRole("checkbox", { name: "Search jobs" }),
    ).not.toBeChecked();
    await expect(
      controls.getByRole("checkbox", { name: "Read job details" }),
    ).toBeChecked();
    const cap = (
      (await (await page.request.get("/api/connections")).json()) as {
        service_type: string;
        authorized: boolean;
        operational: boolean;
      }[]
    ).find((item) => item.service_type === "search");
    expect(cap?.authorized).toBe(false);
    expect(cap?.operational).toBe(false);
    await info.attach("provider-restrictions", {
      body: await page.screenshot({
        path: info.outputPath("provider-restrictions.png"),
        fullPage: true,
      }),
      contentType: "image/png",
    });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  } finally {
    const latest = (
      (await (await page.request.get("/api/connections/search/providers")).json()) as {
        provider_id: string;
        revision: number;
      }[]
    )[0]!;
    await page.request.post(
      `/api/connections/search/providers/${encodeURIComponent(latest.provider_id)}/configure`,
      {
        data: { enabled: true, expected_revision: latest.revision, allowed_scopes: null },
      },
    );
  }
});
