import { expect, test, type Page } from "@playwright/test";

const API_BASE = "http://127.0.0.1:18110";
const FIXTURE_COMPANY = "Acceptance Fixture Employer";
const JOBS_PATH = `/api/jobs?search=${encodeURIComponent(FIXTURE_COMPANY)}`;
type Jobs = { items: { id: string; title: string; company: string }[] };
let storedJobs: Jobs;

test.beforeAll(async ({ request }) => {
  const thread = await request.post(`${API_BASE}/api/assistant/threads`, {
    data: { title: "Production isolation regression" },
  });
  expect(thread.status()).toBe(201);
  const { id } = (await thread.json()) as { id: string };
  const reply = await request.post(`${API_BASE}/api/assistant/threads/${id}/messages`, {
    data: {
      content: "Find remote Python roles accepting Egypt",
      role: "user",
      provenance: "USER_AUTHORITATIVE",
    },
  });
  expect(reply.status()).toBe(201);
  const response = await request.get(`${API_BASE}${JOBS_PATH}`);
  expect(response.ok()).toBe(true);
  storedJobs = (await response.json()) as Jobs;
  expect(
    storedJobs.items.some((job) => job.company === "Acceptance Fixture Employer"),
  ).toBe(true);
  expect(storedJobs.items.map((job) => job.id)).not.toContain("example-job");
});

async function expectStoredJobs(page: Page) {
  // Other acceptance cases seed more than one page. Find the authoritative
  // fixture through the real global filter instead of assuming page one.
  await page
    .getByRole("searchbox", { name: "Search titles and companies" })
    .fill(FIXTURE_COMPANY);
  await expect(
    page.getByText("Acceptance Fixture Employer", { exact: true }),
  ).toBeVisible();
  const result = await page.evaluate(async (path) => {
    const response = await fetch(path);
    return response.json() as Promise<Jobs>;
  }, JOBS_PATH);
  expect(result.items.map((job) => job.id)).toEqual(
    storedJobs.items.map((job) => job.id),
  );
  await expect(page.getByTestId("test-fixture-marker")).toHaveCount(0);
  expect(await page.evaluate(() => navigator.serviceWorker.controller)).toBeNull();
}

test("cannot_activate_mocks_from_local_storage", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("job-agent.msw", "on"));
  await page.goto("/jobs");
  await expectStoredJobs(page);
  await page.reload();
  await expectStoredJobs(page);
});

test("cannot_activate_mocks_from_query_or_devtools_replay", async ({ page }) => {
  const intercepted: string[] = [];
  page.on("response", (response) => {
    if (response.fromServiceWorker()) intercepted.push(response.url());
  });
  await page.addInitScript(() => localStorage.setItem("job-agent.msw", "on"));
  await page.goto("/jobs?msw=on&job-agent.msw=on&VITE_ENABLE_E2E_MSW=true");
  await expectStoredJobs(page);
  await page.evaluate(() => localStorage.setItem("job-agent.msw", "on"));
  await page.reload();
  await expectStoredJobs(page);
  expect(intercepted).toEqual([]);
});

test("stale_msw_registration_is_cleaned_safely", async ({ page }) => {
  await page.goto("/jobs");
  await expectStoredJobs(page);
  await page.evaluate(async () => {
    localStorage.setItem("job-agent.msw", "on");
    localStorage.setItem("candidate-data", "preserve-me");
    await caches.open("unrelated-cache");
    await navigator.serviceWorker.register("/unrelated/offline-worker.js", {
      scope: "/unrelated/",
    });
    await navigator.serviceWorker.register("/mockServiceWorker.js", { scope: "/" });
    await navigator.serviceWorker.ready;
  });
  await expect
    .poll(() => page.evaluate(() => navigator.serviceWorker.controller?.scriptURL))
    .toContain("/mockServiceWorker.js");
  expect(
    await page.evaluate(async () => {
      const response = await fetch("/api/jobs");
      return response.json() as Promise<Jobs>;
    }),
  ).toMatchObject({ items: [{ id: "legacy-fixture" }] });
  await page.reload();
  await expectStoredJobs(page);
  const preserved = await page.evaluate(async () => ({
    scripts: (await navigator.serviceWorker.getRegistrations()).map(
      (r) => r.active?.scriptURL,
    ),
    data: localStorage.getItem("candidate-data"),
    caches: await caches.keys(),
  }));
  expect(preserved.scripts).toEqual([
    expect.stringContaining("/unrelated/offline-worker.js"),
  ]);
  expect(preserved.data).toBe("preserve-me");
  expect(preserved.caches).toContain("unrelated-cache");
});

test("offline_backend_does_not_look_successful", async ({ page }) => {
  // A browser network refusal at the API boundary, with the real production
  // document still reachable; no API response or component state is fabricated.
  await page.route("**/api/**", (route) => route.abort("connectionrefused"));
  await page.addInitScript(() => localStorage.setItem("job-agent.msw", "on"));
  await page.goto("/jobs");
  await expect(
    page.getByText("The API is unreachable.", { exact: true }).first(),
  ).toBeVisible();
  await expect(page.getByText("Senior Backend Engineer", { exact: true })).toHaveCount(0);
  await expect(
    page.getByText("Acceptance Fixture Employer", { exact: true }),
  ).toHaveCount(0);
  await expect(page.getByTestId("test-fixture-marker")).toHaveCount(0);
});
