/**
 * Profile editing journeys (spec §21).
 *
 * Two promises the Profile page makes to the candidate are pinned here,
 * and both are promises about what survives:
 *
 *   - A correction is the candidate's own statement about a fact. Saving
 *     one has to hold across a reload, and what comes back is the
 *     corrected title beside the passage it came from - which never
 *     moves, because the passage is the candidate's own CV words and a
 *     rewrite of the fact must not quietly become a rewrite of the
 *     evidence. The editor puts that passage in view, not behind a
 *     disclosure, and the PATCH carries only what changed.
 *   - Deleting a fact is explicit and confirmed, and the confirmation
 *     names the fact it is about and what is lost. Asking is not
 *     deleting: nothing is sent until the candidate agrees.
 *
 * The API is stubbed at the network boundary with `page.route` rather
 * than with the shared MSW handlers, because those answer
 * `GET /api/profile/facts` with an empty list: there is no fact to
 * correct, so there is no correction and no passage to re-read. The stub
 * keeps the profile and the fact list in memory for the life of the page
 * and applies every write to them, so a reload exercises the round trip
 * the candidate actually cares about - the write landed, and the page
 * re-read what the server now holds. This spec therefore never enables
 * MSW.
 */

import { expect, test, type Page, type Route } from "@playwright/test";

/** The one fact this journey corrects. */
const FACT_ID = "fact-python";
/** The years the CV claimed, and the years the candidate states instead. */
const FACT_TITLE = "6 years of production Python";
const CORRECTED_TITLE = "7 years of production Python";
/** The passage the fact came from, in the CV's own words. */
const CV_EXCERPT = "Six years building Python ingestion pipelines";
/** What the origin badge says about a fact read out of the CV. */
const ORIGIN_BADGE = "Read from your CV";

/* -------------------------------------------------------------------------- */
/* fixtures (shapes copied from the shared MSW handlers)                      */
/* -------------------------------------------------------------------------- */

interface EvidenceSpan {
  source_id: string;
  source_kind: string;
  start: number;
  end: number;
  excerpt: string;
  section: string | null;
}

interface Profile {
  full_name: string;
  email: string;
  phone: string | null;
  location_city: string | null;
  location_country: string | null;
  headline: string | null;
  summary: string | null;
  links: string[];
  original_resume_id: string | null;
  extracted_at: string | null;
}

interface CareerFact {
  id: string;
  category: string;
  title: string;
  organization: string | null;
  description: string | null;
  started_on: string | null;
  ended_on: string | null;
  months_duration: number | null;
  origin: string;
  confidence: number;
  allowed_for_application: boolean;
  is_current: boolean;
  evidence: EvidenceSpan[];
}

/** The contact details a profile edit replaces in full. */
interface ProfileEdit {
  full_name: string;
  email: string;
  phone: string | null;
  location_city: string | null;
  location_country: string | null;
  headline: string | null;
  summary: string | null;
  links: string[];
}

/** The fields a fact correction may carry; every one is optional. */
interface FactEdit {
  title?: string | null;
  organization?: string | null;
  description?: string | null;
  started_on?: string | null;
  ended_on?: string | null;
  months_duration?: number | null;
  allowed_for_application?: boolean;
  is_current?: boolean;
}

/** The session the default local-single-user deployment reports. */
const SESSION = {
  mode: "local_single_user",
  required: false,
  authenticated: false,
  candidate_id: null,
  display_name: null,
} as const;

/** The profile extracted from the candidate's CV. */
const PROFILE: Profile = {
  full_name: "Eslam Aboutaleb",
  email: "eslam@example.com",
  phone: null,
  location_city: "Cairo",
  location_country: "Egypt",
  headline: "Frontend Engineer",
  summary: "Builds accessible, tested frontends.",
  links: [],
  original_resume_id: "resume-1",
  extracted_at: "2026-10-04T00:00:00.000Z",
};

/** One CV fact, with the passage behind it, built fresh per test. */
function careerFact(): CareerFact {
  return {
    id: FACT_ID,
    category: "skill",
    title: FACT_TITLE,
    organization: null,
    description: "Ingestion and RAG services.",
    started_on: "2019-03-01",
    ended_on: null,
    months_duration: 78,
    origin: "cv",
    confidence: 0.92,
    allowed_for_application: true,
    is_current: true,
    evidence: [
      {
        source_id: "resume-1",
        source_kind: "cv_text",
        start: 120,
        end: 168,
        excerpt: CV_EXCERPT,
        section: "Experience",
      },
    ],
  };
}

/**
 * Every dependency healthy, so the readiness notice says nothing and the
 * page under test is only the profile itself.
 */
function readiness() {
  return {
    status: "ready",
    dependencies: [
      { name: "database", healthy: true, latency_ms: 1.2 },
      { name: "redis", healthy: true, latency_ms: 0.4 },
      { name: "llm_gateway", healthy: true, latency_ms: 0.8 },
    ],
    checked_at: new Date().toISOString(),
  };
}

/* -------------------------------------------------------------------------- */
/* the stub                                                                    */
/* -------------------------------------------------------------------------- */

/** One request the browser actually sent, recorded so a test can assert it. */
interface RecordedWrite {
  method: string;
  path: string;
  body: unknown;
}

/**
 * Stub every `/api` request the profile journey needs, on one page.
 *
 * The state lives in this closure, so each test starts from the same
 * CV-extracted profile and the same single fact, and every write is
 * applied to it rather than merely acknowledged: the next GET the page
 * makes - after a save, or after a reload - reads back what was sent.
 */
async function stubApi(page: Page): Promise<{ writes: RecordedWrite[] }> {
  const writes: RecordedWrite[] = [];
  let profile: Profile = { ...PROFILE };
  let facts: CareerFact[] = [careerFact()];

  const record = (route: Route): unknown => {
    // Playwright types this as `any`; the browser sends JSON, so it is
    // read as parsed JSON and narrowed by the handler that applies it.
    const body = route.request().postDataJSON() as unknown;
    writes.push({
      method: route.request().method(),
      path: new URL(route.request().url()).pathname,
      body,
    });
    return body;
  };

  // Registered first, and therefore matched last: Playwright matches
  // routes in the reverse order they are registered, so the specific
  // routes below take precedence over this one. It answers everything
  // else the shell asks for on the way in - the session read at
  // bootstrap, and the event stream the shell opens - with
  // an empty 200, so nothing the shell polls puts an error state on the
  // page under test.
  await page.route("**/api/**", (route) => route.fulfill({ json: {} }));

  await page.route("**/api/work-items**", (route) =>
    route.fulfill({
      json: { items: [], open_count: 0, has_more: false, next_cursor: null },
    }),
  );
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/health/ready", (route) =>
    route.fulfill({ json: readiness() }),
  );

  // A profile write is a full replacement, and the fields the candidate
  // cannot edit stay the server's.
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() === "PUT") {
      const edit = record(route) as ProfileEdit;
      profile = {
        full_name: edit.full_name,
        email: edit.email,
        phone: edit.phone,
        location_city: edit.location_city,
        location_country: edit.location_country,
        headline: edit.headline,
        summary: edit.summary,
        links: [...(edit.links ?? [])],
        original_resume_id: profile.original_resume_id,
        extracted_at: profile.extracted_at,
      };
    }
    await route.fulfill({ json: profile });
  });

  await page.route("**/api/profile/facts", (route) => route.fulfill({ json: facts }));

  await page.route("**/api/profile/facts/*", async (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
    const fact = facts.find((row) => row.id === id);
    if (fact === undefined) {
      await route.fulfill({
        status: 404,
        json: {
          type: "about:blank",
          title: "Not found",
          status: 404,
          code: "not_found",
          detail: `No career fact with id ${id} belongs to you.`,
        },
      });
      return;
    }

    if (route.request().method() === "PATCH") {
      const edit = record(route) as FactEdit;
      // The app sends only the fields it changed, so the merge is the
      // server's own rule: an omitted field is left exactly as it was.
      const updated = { ...fact, ...edit } as CareerFact;
      facts = facts.map((row) => (row.id === id ? updated : row));
      await route.fulfill({ json: updated });
      return;
    }

    if (route.request().method() === "DELETE") {
      record(route);
      facts = facts.filter((row) => row.id !== id);
      await route.fulfill({ status: 204 });
      return;
    }

    await route.fallback();
  });

  return { writes };
}

/**
 * Open the row's passage disclosure the way a reader opens it, and check
 * the passage is the CV's own words rather than the corrected title.
 */
async function expectPassageUnchanged(page: Page) {
  await page.getByText("Where this came from").click();
  const passage = page.getByText(CV_EXCERPT);
  await expect(passage).toBeVisible();
  await expect(passage).toContainText("Six years");
  await expect(passage).not.toContainText(CORRECTED_TITLE);
}

test.describe("profile editing", () => {
  /** What the browser actually sent, rebuilt for every test. */
  let writes: RecordedWrite[] = [];

  test.beforeEach(async ({ page }) => {
    writes = (await stubApi(page)).writes;
  });

  test("correcting a career fact survives a reload, with its passage unchanged", async ({
    page,
  }) => {
    await page.goto("/profile");

    // The fact as the CV left it, and where it came from.
    await expect(page.getByText(FACT_TITLE, { exact: true })).toBeVisible();
    await expect(page.getByText(ORIGIN_BADGE, { exact: true })).toBeVisible();

    // The correction editor shows the passage it came from in view, not
    // behind a disclosure: the candidate writes their own statement with
    // the evidence it does not touch beside them.
    await page.getByRole("button", { name: "Correct this fact" }).click();
    const passageHeading = page.getByRole("heading", {
      name: "The passage this came from",
    });
    await expect(passageHeading).toBeVisible();
    await expect(passageHeading.locator("xpath=following-sibling::ul[1]")).toContainText(
      CV_EXCERPT,
    );
    await expect(passageHeading.locator("xpath=following-sibling::p[1]")).toHaveText(
      "Your correction does not change this passage.",
    );

    // Only what changed travels: the candidate restates the years, and
    // nothing about the passage, the origin or the flags is restated.
    await page.getByLabel("Title").fill(CORRECTED_TITLE);
    await page.getByRole("button", { name: "Save correction" }).click();

    await expect(
      page.getByText("Your correction was saved. The passage it came from is unchanged."),
    ).toBeVisible();
    expect(writes).toEqual([
      {
        method: "PATCH",
        path: `/api/profile/facts/${FACT_ID}`,
        body: { title: CORRECTED_TITLE },
      },
    ]);

    // The row now says the corrected years, and the passage still says
    // the CV's.
    await expect(page.getByText(CORRECTED_TITLE, { exact: true })).toBeVisible();
    await expect(page.getByText(FACT_TITLE, { exact: true })).toHaveCount(0);
    await expectPassageUnchanged(page);

    // A reload re-reads what was saved: the correction is the server's
    // now, not this page's, and it comes back beside the same passage.
    await page.reload();
    await expect(page.getByText(CORRECTED_TITLE, { exact: true })).toBeVisible();
    await expect(page.getByText(FACT_TITLE, { exact: true })).toHaveCount(0);
    await expectPassageUnchanged(page);
    // Loading the page writes nothing; the correction was sent once.
    expect(writes).toHaveLength(1);
  });

  test("deleting a career fact asks first, naming the fact", async ({ page }) => {
    await page.goto("/profile");
    await expect(page.getByText(FACT_TITLE, { exact: true })).toBeVisible();

    // The confirmation names the fact and what losing it costs, and
    // asking does not delete.
    await page.getByRole("button", { name: "Delete this fact" }).click();
    await expect(page.getByText(`Delete “${FACT_TITLE}”?`)).toBeVisible();
    await expect(
      page.getByText(
        "This removes the fact from your profile, and it can no longer ground answers on applications. This cannot be undone.",
      ),
    ).toBeVisible();
    expect(writes).toEqual([]);

    // Keeping it leaves the fact exactly where it was.
    await page.getByRole("button", { name: "Keep fact" }).click();
    await expect(page.getByText(FACT_TITLE, { exact: true })).toBeVisible();
    expect(writes).toEqual([]);

    // Agreeing removes it, and the page says there is nothing left.
    await page.getByRole("button", { name: "Delete this fact" }).click();
    await page.getByRole("button", { name: "Delete fact" }).click();
    await expect(page.getByText(FACT_TITLE, { exact: true })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "No career facts" })).toBeVisible();
    expect(writes).toEqual([
      { method: "DELETE", path: `/api/profile/facts/${FACT_ID}`, body: null },
    ]);
  });

  test("correcting a contact detail survives a reload", async ({ page }) => {
    await page.goto("/profile");
    await expect(page.getByText(FACT_TITLE, { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Edit details" }).click();
    await page.getByLabel("Headline").fill("Senior Frontend Engineer");
    await page.getByRole("button", { name: "Save changes" }).click();

    await expect(page.getByText("Your details were saved.")).toBeVisible();
    // A PUT is a full replacement: the whole profile travels, and an
    // empty optional field goes as null rather than being omitted.
    expect(writes).toEqual([
      {
        method: "PUT",
        path: "/api/profile",
        body: {
          full_name: "Eslam Aboutaleb",
          email: "eslam@example.com",
          phone: null,
          location_city: "Cairo",
          location_country: "Egypt",
          headline: "Senior Frontend Engineer",
          summary: "Builds accessible, tested frontends.",
          links: [],
        },
      },
    ]);

    await page.reload();
    await expect(page.getByText("Senior Frontend Engineer")).toBeVisible();
  });
});
