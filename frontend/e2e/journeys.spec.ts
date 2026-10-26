/**
 * Critical E2E journeys (eng. spec §59), MSW-backed.
 *
 * Journey 1 (new user) runs end-to-end today: the
 * onboarding wizard is built (steps 1-5), and the
 * journey drives it against the MSW contracts -
 * upload, extraction, configuration, and the
 * settings round-trip on completion.
 *
 * Stateful HTTP fixtures assert browser UX contracts. The real engine,
 * PostgreSQL authorization races and fake-employer effects are also exercised
 * in the backend browser/integration suites; these tests make no live-site claims.
 */

import { expect, test, type Page } from "@playwright/test";
import { applicationJourney } from "./fixtures/application-journey";

/** Opt the page into the MSW worker before any app code runs. */
async function enableMocking(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem("job-agent.msw", "on");
  });
}

const CV = "e2e/fixtures/cv.pdf";
const ATS = `http://127.0.0.1:${process.env.E2E_FAKE_ATS_PORT ?? 8931}`;

test("journey 2 - saved exclusions and salary floor retain only eligible jobs", async ({
  page,
}) => {
  const state = await applicationJourney(page);
  state.excluded = ["ExcludedCo"];
  const queries: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/jobs") queries.push(request.url());
  });
  await page.goto("/jobs");
  await expect(
    page.getByRole("heading", { name: "Senior Backend Engineer", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("ExcludedCo", { exact: true })).toHaveCount(0);
  await page
    .getByLabel(/Minimum pay/)
    .first()
    .fill("1000");
  await expect(
    page.getByRole("heading", { name: "Backend low salary", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Senior Backend Engineer", exact: true }),
  ).toBeVisible();
  await page.getByLabel("Search titles and companies").fill("Backend");
  await expect
    .poll(() =>
      queries.some((url) => new URL(url).searchParams.get("search") === "Backend"),
    )
    .toBe(true);
  expect(state.submitted).toBe(0);
});

test("journey 3 - preparation persists the application and selected CV across reload", async ({
  page,
}) => {
  const state = await applicationJourney(page);
  await page.goto("/jobs");
  await page
    .getByRole("button", { name: "Prepare application", exact: true })
    .first()
    .click();
  await expect.poll(() => state.prepared).toBe(true);
  await page.goto("/applications/app-1/review");
  await expect(
    page.getByRole("heading", { name: "Senior Backend Engineer", exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(page.getByText("Original CV", { exact: true }).first()).toBeVisible();
  expect(state.detail.plan.resume_id).toBe("resume-1");
  expect(state.detail.status).toBe("READY_FOR_REVIEW");
  expect(state.submitted).toBe(0);
});

test("journey 4 - fill reaches review with exact observed IDs and an attached document", async ({
  page,
  context,
}) => {
  const employer = await context.newPage();
  const state = await applicationJourney(page, {
    onFill: async () => {
      await employer.goto(`${ATS}/fields/2`);
      await employer.getByLabel("Resume", { exact: true }).setInputFiles(CV);
      expect(
        await employer
          .locator("#resume")
          .evaluate((element) => (element as HTMLInputElement).files?.length),
      ).toBe(1);
    },
  });
  await page.goto("/jobs");
  await page
    .getByRole("button", { name: /Auto-fill to review/i })
    .first()
    .click();
  await expect
    .poll(() => state.detail.fields_filled)
    .toEqual(["full_name", "resume", "why"]);
  await page.goto("/applications/app-1/browser");
  await expect(page.getByRole("heading", { name: "Browser Automation" })).toBeVisible();
  expect(state.detail.attachments).toEqual(["resume-1"]);
  expect(state.submitted).toBe(0);
  await employer.close();
});

test("journey 5 - an unknown employer question requires a candidate answer", async ({
  page,
}) => {
  const state = await applicationJourney(page, { pause: "UNKNOWN_QUESTION" });
  await page.goto("/applications/app-1/browser");
  await page.getByLabel(/Notice period at your current employer/).fill("One month");
  await page.getByRole("button", { name: "Save answers and continue" }).click();
  await expect.poll(() => state.detail.pause).toBeNull();
  expect(
    state.detail.plan.fields.find((field) => field.field_id === "notice"),
  ).toMatchObject({ answer: "One month", origin: "USER_PROVIDED" });
  await page.reload();
  await expect(page.getByRole("region", { name: "User action required" })).toHaveCount(0);
  expect(state.submitted).toBe(0);
});

test("journey 6 - OTP stops automation and resumes only after manual browser input", async ({
  page,
  context,
}) => {
  const employer = await context.newPage();
  const state = await applicationJourney(page, {
    pause: "OTP_REQUIRED",
    onSurface: async () => {
      await employer.goto(`${ATS}/fields/otp`);
    },
    onResume: async () => {
      await expect(
        employer.getByRole("heading", { name: "Senior Backend Engineer" }),
      ).toBeVisible();
    },
  });
  await page.goto("/applications/app-1/browser");
  await expect(page.getByText(/agent will not answer this itself/i)).toBeVisible();
  expect(
    state.requests.filter((request) => request.path.endsWith("/resume")),
  ).toHaveLength(0);
  await page.getByRole("button", { name: "Continue in browser", exact: true }).click();
  await expect(employer.getByLabel("Verification code")).toBeVisible();
  await employer.getByLabel("Verification code").fill("482913");
  await employer.getByRole("button", { name: "Continue", exact: true }).click();
  await page
    .getByRole("button", { name: "I have finished — continue the run", exact: true })
    .click();
  await expect.poll(() => state.detail.status).toBe("READY_FOR_REVIEW");
  expect(state.submitted).toBe(0);
  await employer.close();
});

test("journey 7 - editing invalidates preview and explicit confirmation produces one receipt", async ({
  page,
  context,
}) => {
  const employer = await context.newPage();
  let clicks = 0;
  const state = await applicationJourney(page, {
    onSubmit: async () => {
      await employer.goto(`${ATS}/matrix/greenhouse/success`);
      await employer
        .getByLabel("Name", { exact: true })
        .fill(state.detail.plan.fields[0]!.answer);
      await employer
        .getByRole("button", { name: "Submit Application", exact: true })
        .click();
      await expect(
        employer.getByRole("heading", { name: "Thank you for your application" }),
      ).toBeVisible();
      clicks++;
    },
  });
  state.answers = state.detail.plan.fields
    .filter((field) => field.kind !== "FILE")
    .map((field) => ({
      id: field.field_id,
      field_id: field.field_id,
      question_text: field.label,
      category: field.category,
      value: field.answer,
      origin: "MANUAL",
      needs_user_input: false,
      edited_by_user: true,
    }));
  await page.goto("/applications/app-1/review");
  await page.getByRole("button", { name: "Edit Full name" }).click();
  await page
    .getByRole("textbox", { name: "Your answer", exact: true })
    .fill("Reviewed Synthetic Name");
  await page.getByRole("button", { name: "Save answer", exact: true }).click();
  await page.getByRole("radio", { name: /prefer not to answer/i }).click();
  await page.getByRole("button", { name: "Submit application", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("Reviewed Synthetic Name");
  expect(clicks).toBe(0);
  await page.getByRole("button", { name: "Confirm and submit this application" }).click();
  await expect.poll(() => state.submitted).toBe(1);
  expect(clicks).toBe(1);
  const approved = state.requests.find((request) =>
    request.path.endsWith("/approve"),
  )?.body;
  expect(approved).toMatchObject({ approved: true, preview_token: "preview:1" });
  const submitted = state.requests.find((request) =>
    request.path.endsWith("/submit"),
  )?.body;
  expect(submitted).toMatchObject({ authorization_id: "authorization:1" });
  await page.reload();
  expect(state.detail.status).toBe("SUBMITTED");
  await expect(
    page.getByRole("button", { name: "Submit application", exact: true }),
  ).toBeDisabled();
  await employer.close();
});

test.describe("critical journeys", () => {
  test("journey 1 - new user: open app, upload CV, configure search, finish onboarding", async ({
    page,
  }) => {
    await enableMocking(page);

    // 1. Open the app as a new user: the wizard's
    //    first step is the entry point.
    await page.goto("/onboarding/1");
    await expect(
      page.getByRole("heading", { level: 2, name: "Upload your CV" }),
    ).toBeVisible();

    // 2. Upload the CV. The upload reports progress
    //    and the extraction is polled; with MSW the
    //    round-trip is instant, so the journey waits
    //    for the review the flow lands on.
    await page.setInputFiles("#cv-file", CV);
    await expect(page.getByTestId("extraction-review")).toBeVisible();
    // The extracted profile is shown for review.
    await expect(page.getByText("Eslam Aboutaleb")).toBeVisible();

    // 3. Configure the search: target roles.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: "What roles are you targeting?" }),
    ).toBeVisible();
    await page.getByLabel("Target role").fill("Frontend Engineer");
    await page.getByRole("button", { name: "Add role" }).click();
    await expect(page.getByTestId("role-list")).toBeVisible();
    await expect(page.getByLabel("Role 1")).toHaveValue("Frontend Engineer");

    // 4. Locations and remote type.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: "Where will you work?" }),
    ).toBeVisible();
    await page.getByLabel("Location").fill("Cairo");
    await page.getByRole("button", { name: "Add location" }).click();
    await expect(page.getByTestId("location-list")).toBeVisible();
    await page.getByLabel("Global").check();

    // 5. Salary expectations.
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(page.getByRole("heading", { level: 2, name: /salary/i })).toBeVisible();
    await page.getByLabel("Minimum salary in EGP").fill("40000");
    await page.getByLabel("Minimum salary in USD").fill("20000");

    // 6. Limits (defaults are valid).
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(
      page.getByRole("heading", { level: 2, name: /applications/i }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Continue" }).click();

    // 7. Excluded companies (both lists optional, so
    //    nothing is added here).
    await expect(
      page.getByRole("heading", { level: 2, name: /companies to exclude/i }),
    ).toBeVisible();
    await page.getByLabel("Excluded company").fill("Noisy Agency");
    await page.getByRole("button", { name: "Add excluded company" }).click();
    await expect(page.getByLabel("Excluded company 1")).toHaveValue("Noisy Agency");
    await page.getByRole("button", { name: "Continue" }).click();

    // 8. Advanced filters: one technology and the
    //    permissive default on everything else.
    await expect(
      page.getByRole("heading", { level: 2, name: /filters to add/i }),
    ).toBeVisible();
    await page.getByLabel("Required technology").fill("Python");
    await page.getByRole("button", { name: "Add technology" }).click();
    await expect(page.getByRole("list", { name: "Required technologies" })).toContainText(
      "Python",
    );
    await page.getByRole("button", { name: "Continue" }).click();

    // 9. Review, then start the search: the wizard
    //    reads the stored settings, merges its fields
    //    in, writes them back, and queues a run.
    await expect(
      page.getByRole("heading", { level: 2, name: /review your preferences/i }),
    ).toBeVisible();
    // The review reads the draft back, so every answer made above is
    // on screen before anything is written.
    await expect(page.getByText("Frontend Engineer")).toBeVisible();
    await expect(page.getByText("Noisy Agency")).toBeVisible();
    await expect(page.getByText("Python")).toBeVisible();
    await page.getByRole("button", { name: "Start job search" }).click();

    // 10. Completion: the preferences are saved, the run is
    //     queued, and the user is told what happens next.
    await expect(
      page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
    ).toBeVisible();
    await expect(page.getByText(/your search preferences are saved/i)).toBeVisible();

    // 8. The dashboard is the landing point. (Discovery
    //    itself - "start discovery, see jobs" - is the
    //    F2 dashboard; until it lands the journey ends
    //    at the dashboard shell.)
    await page.getByRole("link", { name: "Go to the dashboard" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Dashboard" }),
    ).toBeVisible();
  });

  test("journey 1 - a mid-wizard reload resumes where the candidate left off", async ({
    page,
  }) => {
    await enableMocking(page);
    await page.goto("/onboarding/2");
    await page.getByLabel("Target role").fill("Backend Engineer");
    await page.getByRole("button", { name: "Add role" }).click();

    // A reload restores the draft from sessionStorage:
    // the role survives the reload.
    await page.reload();
    await expect(page.getByLabel("Role 1")).toHaveValue("Backend Engineer");

    // The restore notice is announced on the first
    // step, with a way to start over.
    await page.getByRole("link", { name: "CV upload" }).click();
    await expect(page.getByText(/resumed from where you left off/i)).toBeVisible();
    await expect(page.getByRole("button", { name: "Start over" })).toBeVisible();
  });
});
