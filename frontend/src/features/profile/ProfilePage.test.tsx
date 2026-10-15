/**
 * The Profile page's writes and reads (spec §20, §21).
 *
 * This is the page that makes the truthfulness boundary visible. Everything
 * on it was read out of the candidate's own documents, and when the candidate
 * takes ownership of a fact they are writing a statement of their own — not
 * repairing the CV. What is pinned here is that the boundary is real rather
 * than a sentence on a page:
 *
 *  - **A correction is a write, and the write is partial.** Only the field the
 *    candidate actually changed travels. An untouched organization, date,
 *    duration or flag is left out of the body, so the server leaves what it
 *    holds alone — and, critically, editing the text cannot quietly re-permit
 *    a fact the candidate had refused. The permission moves only when its own
 *    box moves, and it travels as its own field.
 *  - **Provenance is carried through untouched.** `origin`, the extraction
 *    confidence and the passage a fact came from are absent from the payload
 *    and are re-read from the server afterwards. A row that shows the
 *    corrected title beside the same excerpt, the same section and the same
 *    confidence is the UI refusing to imply that a candidate's own sentence
 *    has become CV evidence.
 *  - **A refusal arrives in the API's own words, with the editor still open.**
 *    The `detail` and the `trace_id` are shown, the text that was refused is
 *    still in the input, and the write was attempted exactly once. Closing the
 *    editor over a refused write — or retrying it silently — is how a
 *    candidate loses the thing they just wrote.
 *  - **The contact details are a full replacement.** A PUT carries every
 *    field, with an empty optional one sent as an explicit null, because the
 *    body replaces what is stored rather than patching it.
 *
 * The passage beside the editor is the same passage the row shows under
 * "Where this came from": both render `CareerFact.evidence`, and neither is
 * ever built out of the corrected title.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import type {
  CandidateProfile,
  CareerFact,
  FactEditPayload,
  ProfileEditPayload,
  ReadinessResponse,
} from "@/lib/api";

import { renderAt, waitForRoute } from "@/features/applications/test-render";

/**
 * Every dependency healthy.
 *
 * The shared default reports `llm_gateway` unhealthy so that a test of the
 * readiness notice has something to see. That warning would otherwise sit on
 * this page in every test below, announced as a live region while the tests
 * assert on the page's own statuses.
 */
const HEALTHY_READINESS: ReadinessResponse = {
  status: "ready",
  dependencies: [
    { name: "database", healthy: true, latency_ms: 1.2 },
    { name: "redis", healthy: true, latency_ms: 0.4 },
    { name: "llm_gateway", healthy: true, latency_ms: 0.8 },
  ],
  checked_at: "2026-10-04T00:00:00.000Z",
};

/** The full fact a CV extraction produces, with the passage behind it. */
function careerFact(overrides: Partial<CareerFact> = {}): CareerFact {
  return {
    id: "fact-python",
    category: "skill",
    title: "6 years of production Python",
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
        excerpt: "Six years building Python ingestion pipelines",
        section: "Experience",
      },
    ],
    ...overrides,
  };
}

/** The profile the CV upload extracted. */
function candidateProfile(overrides: Partial<CandidateProfile> = {}): CandidateProfile {
  return {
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
    ...overrides,
  };
}

/** A fact the candidate typed themselves: nothing to check it against. */
const NOTICE_FACT = careerFact({
  id: "fact-notice",
  title: "One calendar month notice",
  origin: "user",
  confidence: 1,
  allowed_for_application: false,
  evidence: [],
});

/**
 * Everything a test needs to observe about the page's traffic.
 *
 * The reads are counted and the writes recorded so a test asserts on the
 * request that actually left the page — the path, the exact body, and
 * whether the list was read again after a save — rather than on a state that
 * merely looks as though it did.
 */
interface ProfileStore {
  facts: CareerFact[];
  profile: CandidateProfile;
  factReads: number;
  profileReads: number;
  patches: Array<{ path: string; body: FactEditPayload }>;
  puts: ProfileEditPayload[];
  deletes: string[];
}

/** Register the page's reads over a store the writes can mutate. */
function setupProfile(
  options: { facts?: CareerFact[]; profile?: CandidateProfile } = {},
) {
  const store: ProfileStore = {
    facts: options.facts ?? [careerFact()],
    profile: options.profile ?? candidateProfile(),
    factReads: 0,
    profileReads: 0,
    patches: [],
    puts: [],
    deletes: [],
  };
  server.use(
    http.get("/api/health/ready", () => HttpResponse.json(HEALTHY_READINESS)),
    http.get("/api/profile", () => {
      store.profileReads += 1;
      return HttpResponse.json(store.profile);
    }),
    http.get("/api/profile/facts", () => {
      store.factReads += 1;
      return HttpResponse.json(store.facts);
    }),
  );
  return store;
}

/**
 * The writes, answered the way the API answers them.
 *
 * A PATCH applies only the fields it was given and answers with the stored
 * fact, a PUT replaces the whole profile, and a DELETE removes the fact and
 * answers 204. Each success is followed by the page re-reading, which is the
 * half that matters: the row has to show what the server holds rather than
 * what the editor remembered typing.
 */
function writesFor(store: ProfileStore) {
  return [
    http.patch("/api/profile/facts/:id", async ({ request, params }) => {
      const id = String(params.id);
      const body = (await request.json()) as FactEditPayload;
      store.patches.push({ path: `/api/profile/facts/${id}`, body });
      const stored = store.facts.find((fact) => fact.id === id);
      // Only what the write carried is applied: a field the editor left out
      // of the payload keeps the value the server already held, which is the
      // same rule the payload-building follows.
      if (stored) {
        if (typeof body.title === "string") stored.title = body.title;
        if (typeof body.organization === "string")
          stored.organization = body.organization;
        if (typeof body.description === "string") stored.description = body.description;
        if (typeof body.started_on === "string") stored.started_on = body.started_on;
        if (typeof body.ended_on === "string") stored.ended_on = body.ended_on;
        if (typeof body.months_duration === "number") {
          stored.months_duration = body.months_duration;
        }
        if (body.allowed_for_application !== undefined) {
          stored.allowed_for_application = body.allowed_for_application;
        }
        if (body.is_current !== undefined) stored.is_current = body.is_current;
      }
      return HttpResponse.json(stored ?? careerFact({ id }));
    }),
    http.put("/api/profile", async ({ request }) => {
      const body = (await request.json()) as ProfileEditPayload;
      store.puts.push(body);
      // The PUT is a replacement, so the profile the next read answers with
      // is what was stored plus the fields a read cannot change.
      store.profile = {
        ...body,
        original_resume_id: "resume-1",
        extracted_at: "2026-10-04T00:00:00.000Z",
      };
      return HttpResponse.json(store.profile);
    }),
    http.delete("/api/profile/facts/:id", ({ params }) => {
      const id = String(params.id);
      store.deletes.push(`/api/profile/facts/${id}`);
      store.facts = store.facts.filter((fact) => fact.id !== id);
      return new HttpResponse(null, { status: 204 });
    }),
  ];
}

/**
 * A parked gate, the shape `@/test/render`'s `createGate()` hands out: a
 * handler built on `gate.wait()` does not answer until the test calls
 * `gate.release()`, which is the only way to observe a write that is
 * genuinely in flight.
 *
 * It is reproduced here rather than imported because that module also
 * registers a `beforeAll` that calls `server.listen()`, and MSW refuses a
 * second `listen()` on an already-enabled network: importing it alongside
 * `@/features/applications/test-render` (which listens too, and stubs the
 * event stream the shell opens) fails the whole file before a test runs. The
 * gate is a promise; what a test needs from it is the parking.
 */
function createGate() {
  let open!: () => void;
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  return {
    wait: () => opened,
    release: () => open(),
  };
}

/** The `li` that holds one fact, addressed by what the fact says. */
function factRow(title: string): HTMLElement {
  return screen.getByText(title).closest("li") as HTMLElement;
}

/**
 * The correction form's Title input, addressed through the row it belongs to:
 * with two facts on the page, an editor opened on one must not be reachable
 * as the other's.
 */
function titleInput(row: HTMLElement): HTMLElement {
  const editor = within(row).getByRole("form", { name: "Correct this fact" });
  return within(editor).getByRole("textbox", { name: "Title" });
}

/** The candidate's contact details, with its own edit form. */
function detailsSection(): HTMLElement {
  return screen.getByRole("region", { name: "Your details" });
}

describe("career fact corrections", () => {
  it("saves a corrected fact and re-reads it with its provenance intact", async () => {
    const store = setupProfile();
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Correct this fact" }));

    // The passage is on screen beside the form that rewrites what the fact
    // says, with the note that the passage is not what is being rewritten.
    expect(
      screen.getByRole("heading", { name: "The passage this came from" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Your correction does not change this passage."),
    ).toBeInTheDocument();
    // It is the CV's own words, and it appears twice for that reason: in the
    // row's "Where this came from" and beside the editor. Neither is built
    // from the title the candidate is typing.
    expect(
      screen.getAllByText("Experience: “Six years building Python ingestion pipelines”"),
    ).toHaveLength(2);

    // Only the title changes. Nothing about the dates, the duration, the
    // organization, the description or the permission is touched.
    await user.clear(titleInput(row));
    await user.type(titleInput(row), "7 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Save correction" }));

    await waitFor(() => expect(store.patches).toHaveLength(1));
    expect(store.patches[0]?.path).toBe("/api/profile/facts/fact-python");
    // Exactly what changed, and nothing else: an untouched field is omitted
    // so the server leaves the stored value alone.
    expect(store.patches[0]?.body).toEqual({ title: "7 years of production Python" });

    // The row confirms the save and names what did not move.
    const saved = await screen.findByText(
      "Your correction was saved. The passage it came from is unchanged.",
    );
    expect(saved).toHaveAttribute("role", "status");

    // The list is re-read rather than patched in place.
    await waitFor(() => expect(store.factReads).toBeGreaterThan(1));

    const corrected = factRow("7 years of production Python");
    // The passage and the confidence are whatever the server holds, not
    // whatever the editor typed: a candidate's own sentence about a fact is
    // still not evidence from the CV.
    const evidence = within(corrected)
      .getByText("Where this came from")
      .closest("details") as HTMLElement;
    expect(
      within(evidence).getByText(
        "Experience: “Six years building Python ingestion pipelines”",
      ),
    ).toBeInTheDocument();
    expect(within(evidence).getByText("Extraction confidence: 92%")).toBeInTheDocument();
    // Nor does a rewrite move the fact's origin: it was read from the CV
    // before the correction and it still is.
    expect(within(corrected).getAllByText("Read from your CV")).not.toHaveLength(0);
  });

  it("carries a permission change as its own field", async () => {
    const store = setupProfile();
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Correct this fact" }));

    // The permission is the candidate's own act: unchecking the box is the
    // only way the fact stops being sent, and it travels on its own.
    const permission = within(row).getByRole("checkbox", {
      name: "Applications may use this fact",
    });
    expect(permission).toBeChecked();
    await user.click(permission);
    await user.click(within(row).getByRole("button", { name: "Save correction" }));

    await waitFor(() => expect(store.patches).toHaveLength(1));
    // The title is carried because the payload always carries it; the flag is
    // carried because it was the thing that changed. An unchanged box is not
    // restated, so an edit to the text alone could never re-permit the fact.
    expect(store.patches[0]?.body).toEqual({
      title: "6 years of production Python",
      allowed_for_application: false,
    });

    // And the re-read row says so, rather than leaving it to the editor.
    await waitFor(() => expect(store.factReads).toBeGreaterThan(1));
    expect(
      await within(factRow("6 years of production Python")).findByText("Never sent"),
    ).toBeInTheDocument();
  });

  it("shows the API's reason when a write is refused, and keeps the editor open", async () => {
    const store = setupProfile();
    server.use(
      http.patch("/api/profile/facts/:id", async ({ request, params }) => {
        const body = (await request.json()) as FactEditPayload;
        store.patches.push({ path: `/api/profile/facts/${String(params.id)}`, body });
        return HttpResponse.json(
          {
            type: "about:blank",
            title: "Fact refused",
            status: 422,
            code: "validation_failed",
            detail: "a career fact must have a title",
            trace_id: "trace-fact-1",
          },
          { status: 422 },
        );
      }),
    );
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Correct this fact" }));
    await user.clear(titleInput(row));
    await user.type(titleInput(row), "7 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Save correction" }));

    // The reason is the API's own, trace included: "something went wrong"
    // would leave the candidate with nothing to act on.
    const refusal = (await screen.findByText("a career fact must have a title")).closest(
      "[role='alert']",
    ) as HTMLElement;
    expect(refusal).toHaveTextContent("a career fact must have a title");
    expect(refusal).toHaveTextContent("trace-fact-1");

    // The editor is still open over the text that was refused...
    expect(titleInput(row)).toHaveValue("7 years of production Python");
    // ...and it can be saved again, once the candidate has fixed it.
    expect(within(row).getByRole("button", { name: "Save correction" })).toBeEnabled();
    // The write was attempted once: a refusal must not be retried silently
    // behind the candidate's back.
    expect(store.patches).toHaveLength(1);
  });

  it("refuses to send a fact with nothing to say", async () => {
    const store = setupProfile();
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Correct this fact" }));
    // A blank title is a fact that says nothing, and the write that would
    // carry it is never made: the check is here, not a round-trip the server
    // would have to refuse.
    await user.clear(titleInput(row));
    await user.click(within(row).getByRole("button", { name: "Save correction" }));

    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "A fact needs something to say.",
    );
    expect(store.patches).toEqual([]);
  });
});

describe("career fact deletion", () => {
  it("asks before deleting a fact, then removes it", async () => {
    const store = setupProfile({ facts: [careerFact(), NOTICE_FACT] });
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Delete this fact" }));

    // The confirmation names the fact it is about and what is lost, so
    // nobody deletes a row they were not reading.
    expect(
      within(row).getByText("Delete “6 years of production Python”?"),
    ).toBeInTheDocument();
    expect(
      within(row).getByText(
        "This removes the fact from your profile, and it can no longer ground answers on applications. This cannot be undone.",
      ),
    ).toBeInTheDocument();
    // Nothing has been sent yet: the click asked a question, it did not act.
    expect(store.deletes).toEqual([]);

    // "Keep fact" answers the question in the negative and the fact stays.
    await user.click(within(row).getByRole("button", { name: "Keep fact" }));
    expect(within(row).getByText("6 years of production Python")).toBeInTheDocument();
    expect(store.deletes).toEqual([]);

    // Asked again, and this time confirmed.
    await user.click(within(row).getByRole("button", { name: "Delete this fact" }));
    await user.click(within(row).getByRole("button", { name: "Delete fact" }));

    await waitFor(() =>
      expect(store.deletes).toEqual(["/api/profile/facts/fact-python"]),
    );
    // The re-read shows what the server actually holds now: the fact is gone
    // and the candidate's own statement is still there.
    await waitFor(() => expect(store.factReads).toBeGreaterThan(1));
    expect(screen.queryByText("6 years of production Python")).toBeNull();
    expect(screen.getByText("One calendar month notice")).toBeInTheDocument();
  });
});

describe("contact details", () => {
  it("saves a corrected contact detail and re-reads the profile", async () => {
    const store = setupProfile();
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const details = detailsSection();
    await user.click(within(details).getByRole("button", { name: "Edit details" }));
    const headline = within(details).getByRole("textbox", { name: "Headline" });
    await user.clear(headline);
    await user.type(headline, "Senior Frontend Engineer");
    await user.click(within(details).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(store.puts).toHaveLength(1));
    // A PUT is a full replacement, so the whole profile travels: an empty
    // optional field is an explicit null - the candidate stating they have
    // none - rather than a field the server would have to guess about.
    expect(store.puts[0]).toEqual({
      full_name: "Eslam Aboutaleb",
      email: "eslam@example.com",
      phone: null,
      location_city: "Cairo",
      location_country: "Egypt",
      headline: "Senior Frontend Engineer",
      summary: "Builds accessible, tested frontends.",
      links: [],
    });

    const saved = await screen.findByText("Your details were saved.");
    expect(saved).toHaveAttribute("role", "status");
    // The profile is read again rather than trusted to remember itself, so
    // the page shows the stored headline and not the typed one.
    await waitFor(() => expect(store.profileReads).toBeGreaterThan(1));
    expect(screen.getByText("Senior Frontend Engineer")).toBeInTheDocument();
  });

  it("refuses to save a profile with no name or email", async () => {
    const store = setupProfile();
    server.use(...writesFor(store));
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const details = detailsSection();
    await user.click(within(details).getByRole("button", { name: "Edit details" }));
    // A profile with no identity is not a profile the API would accept, and
    // the values already typed must not be thrown away by the refusal.
    await user.clear(within(details).getByRole("textbox", { name: "Full name" }));
    await user.clear(within(details).getByRole("textbox", { name: "Email" }));
    await user.click(within(details).getByRole("button", { name: "Save changes" }));

    expect(await within(details).findByRole("alert")).toHaveTextContent(
      "A profile needs a name and an email.",
    );
    expect(store.puts).toEqual([]);
  });
});

describe("facts as read", () => {
  it("names what each fact is and whether applications may use it", async () => {
    setupProfile({ facts: [careerFact(), NOTICE_FACT] });
    renderAt("/profile");
    await waitForRoute("Profile");

    // The CV's own words, and permitted: stated, not inferred from a colour.
    const extracted = factRow("6 years of production Python");
    expect(within(extracted).getAllByText("Read from your CV")).not.toHaveLength(0);
    expect(within(extracted).getByText("Used on applications")).toBeInTheDocument();

    // The candidate's own statement, and not permitted. It has no passage, so
    // the page says it cannot be checked against the CV rather than letting
    // it look as grounded as the others.
    const stated = factRow("One calendar month notice");
    expect(within(stated).getAllByText("Your own statement")).not.toHaveLength(0);
    expect(within(stated).getByText("Never sent")).toBeInTheDocument();
    expect(
      within(stated).getByText(
        "This fact has no passage attached, so it cannot be checked against your CV.",
      ),
    ).toBeInTheDocument();
  });
});

describe("a write in flight", () => {
  it("shows a write in flight", async () => {
    const store = setupProfile();
    // The PATCH is parked, so the page is genuinely waiting on the server
    // while the assertions about the pending state are made. Without the gate
    // the mutation would resolve before the test could look at it.
    const gate = createGate();
    server.use(
      http.patch("/api/profile/facts/:id", async ({ request, params }) => {
        const body = (await request.json()) as FactEditPayload;
        store.patches.push({ path: `/api/profile/facts/${String(params.id)}`, body });
        await gate.wait();
        const stored = store.facts.find((fact) => fact.id === String(params.id));
        if (stored && typeof body.title === "string") stored.title = body.title;
        return HttpResponse.json(stored ?? careerFact({ id: String(params.id) }));
      }),
    );
    const user = userEvent.setup();
    renderAt("/profile");
    await waitForRoute("Profile");

    const row = factRow("6 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Correct this fact" }));
    await user.clear(titleInput(row));
    await user.type(titleInput(row), "7 years of production Python");
    await user.click(within(row).getByRole("button", { name: "Save correction" }));

    // The page says the write is in flight, and the button cannot be pressed
    // a second time while it is.
    const saving = await screen.findByText("Saving…");
    expect(saving).toHaveAttribute("role", "status");
    expect(within(row).getByRole("button", { name: "Save correction" })).toBeDisabled();

    gate.release();

    // And the save lands once the server answers.
    expect(
      await screen.findByText(
        "Your correction was saved. The passage it came from is unchanged.",
      ),
    ).toBeInTheDocument();
    expect(store.patches).toHaveLength(1);
  });
});

describe("the reads' own states", () => {
  it("keeps the empty and error states of the reads", async () => {
    // Nothing has been extracted yet: an empty list, and a page that is still
    // the candidate's profile rather than a failure.
    setupProfile({ facts: [] });
    const empty = renderAt("/profile");
    await waitForRoute("Profile");

    expect(screen.getByRole("heading", { name: "No career facts" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "Upload your CV to extract facts. Each one keeps a link to the passage it came from.",
      ),
    ).toBeInTheDocument();
    // The details read is independent of the facts read, so the contact
    // details still render while there is nothing to correct.
    expect(detailsSection()).toBeInTheDocument();
    empty.unmount();

    // The facts read itself fails: the reason is the API's own, and the
    // profile section above it is unaffected by a store that went away.
    const store = setupProfile();
    server.use(
      http.get("/api/profile/facts", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Error",
            status: 500,
            code: "internal_error",
            detail: "The fact store is unavailable.",
            trace_id: "trace-facts-500",
          },
          { status: 500 },
        ),
      ),
    );
    renderAt("/profile");
    await waitForRoute("Profile");

    const failure = (await screen.findByText("The fact store is unavailable.")).closest(
      "[role='alert']",
    ) as HTMLElement;
    expect(failure).toHaveTextContent("The fact store is unavailable.");
    expect(failure).toHaveTextContent("trace-facts-500");
    expect(detailsSection()).toBeInTheDocument();
    // The reads it did not need are untouched by a failed one.
    expect(store.profileReads).toBeGreaterThan(0);
  });
});
