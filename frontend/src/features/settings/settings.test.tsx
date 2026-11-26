/**
 * The settings page (spec §56).
 *
 * Every persisted search preference, editable after onboarding. The
 * page's contract is narrower than it looks, and the tests are written
 * against that narrower contract:
 *
 *  - **A save carries the version it was read at.** The backend
 *    refuses a write based on a version that has moved on, so the page
 *    sends `version` and a refused save must say so rather than
 *    retrying silently forever.
 *  - **A conflict is retried once, against fresh state.** One retry
 *    with the version the API just reported is what optimistic
 *    concurrency means here. A second conflict is a real conflict and
 *    is surfaced.
 *  - **A refusal is shown as the backend wrote it.** `detail` and
 *    `rule`, never "something went wrong": the reason is the whole
 *    value of the refusal.
 *  - **A salary floor is keyed by currency and cadence.** `EGP/MONTH`
 *    is not the same floor as `EGP/YEAR`, so the form keeps both the
 *    amount and the cadence and sends the key the backend parses.
 *
 * **Handler order matters.** MSW resolves a request against the
 * *first* matching handler in a `server.use(...)` list, so the specific
 * override in each test comes first and the general feature handlers
 * come last.
 */

import { beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import type { SettingsPayload, SettingsResponse } from "@/lib/api";
import { server } from "@/test/server";
import { createGate, loadingNodes, renderAt, waitForRoute } from "@/test/render";

import { problem, settings, settingsHandlers } from "./msw";

/** The stop state every settings test starts from: running, both paths set. */
const RUNNING_STOP_STATE = {
  stopped: false,
  trigger: null,
  stop_file: "/opt/job-agent/STOP",
  stop_state_file: "var/system/stop.json",
};

/**
 * The stop state, answered on every mount.
 *
 * Registered in a `beforeEach` rather than at module scope because
 * `@/test/render` resets the handlers after each test: a module-level
 * handler would answer the first test's mount and nothing after it,
 * leaving the page reading a stop state from the network.
 */
beforeEach(() => {
  server.use(
    http.get("/api/settings/system", () => HttpResponse.json(RUNNING_STOP_STATE)),
    http.patch("/api/settings/system", async ({ request }) => {
      const body = (await request.json()) as { stopped: boolean };
      return HttpResponse.json({
        stopped: body.stopped,
        trigger: body.stopped ? "settings" : null,
        stop_file: RUNNING_STOP_STATE.stop_file,
        stop_state_file: RUNNING_STOP_STATE.stop_state_file,
      });
    }),
  );
});

async function renderSettings() {
  renderAt("/settings");
  await waitForRoute("Settings");
}

describe("settings — loading", () => {
  it("shows a loading state with no form, then the form when it arrives", async () => {
    const gate = createGate();
    server.use(
      http.get("/api/settings", async () => {
        await gate.wait();
        return HttpResponse.json(settings());
      }),
      ...settingsHandlers(),
    );
    renderAt("/settings");

    await waitFor(() => expect(loadingNodes()).not.toHaveLength(0));
    expect(screen.getByText(/loading your preferences/i)).toBeInTheDocument();
    // No editable control may be on screen before the values are read: a
    // form rendered against nothing would invite a candidate to save
    // their preferences back over their own.
    expect(screen.queryByLabelText(/^target role$/i)).toBeNull();

    gate.release();

    expect(await screen.findByLabelText(/^target role$/i)).toBeInTheDocument();
    expect(loadingNodes()).toHaveLength(0);
  });

  it("names the backend's reason when the preferences cannot be read", async () => {
    server.use(
      http.get("/api/settings", () =>
        problem(500, "internal_error", "Your preferences could not be read.", {
          trace_id: "trace-settings-read",
        }),
      ),
      ...settingsHandlers(),
    );
    renderAt("/settings");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Your preferences could not be read.");
    expect(alert).toHaveTextContent("trace-settings-read");
  });
});

describe("settings — every preference is editable", () => {
  it("shows roles, locations, remote scope, seniority and limits", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    const form = await screen.findByRole("form", { name: /search preferences/i });

    // Roles and locations are list controls: each has an entry field.
    expect(within(form).getByLabelText(/^target role$/i)).toBeInTheDocument();
    expect(within(form).getByDisplayValue("Backend Engineer")).toBeInTheDocument();
    expect(within(form).getByDisplayValue("Cairo")).toBeInTheDocument();

    // Remote scope and seniority are enumerations with closed vocabularies.
    expect(within(form).getByLabelText(/remote scope/i)).toBeInTheDocument();
    expect(within(form).getByLabelText(/^senior$/i)).toBeInTheDocument();
    expect(within(form).getByLabelText(/^senior$/i)).toBeChecked();

    // Limits are numbers with bounds the backend enforces.
    expect(within(form).getByLabelText(/jobs to discover per cycle/i)).toHaveValue(50);
    expect(within(form).getByLabelText(/applications to submit per cycle/i)).toHaveValue(
      5,
    );
  });

  it("shows salary floors with their currency and cadence", async () => {
    server.use(
      ...settingsHandlers({
        settings: settings({ salary_floors: { "EGP/MONTH": 40000, "USD/YEAR": 20000 } }),
      }),
    );
    await renderSettings();

    expect(await screen.findByLabelText(/minimum salary in egp/i)).toHaveValue(40000);
    expect(screen.getByLabelText(/egp period/i)).toHaveTextContent("MONTH");
    expect(screen.getByLabelText(/minimum salary in usd/i)).toHaveValue(20000);
    expect(screen.getByLabelText(/usd period/i)).toHaveTextContent("YEAR");
  });

  it("shows the excluded and preferred company lists", async () => {
    server.use(
      ...settingsHandlers({
        settings: settings({
          excluded_companies: { names: ["Quiet Harbor"], mode: "substring" },
          preferred_companies: { names: ["Example Labs"], mode: "substring" },
        }),
      }),
    );
    await renderSettings();

    expect(await screen.findByDisplayValue("Quiet Harbor")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Example Labs")).toBeInTheDocument();
  });

  it("shows the advanced filters: freshness, complexity, disclosed salary, technologies", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    expect(await screen.findByLabelText(/job freshness/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/complexity ceiling/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/only disclosed salary/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^required technology$/i)).toBeInTheDocument();
  });

  it("adds a role to the list it is added to, without persisting anything yet", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    await user.type(await screen.findByLabelText(/^target role$/i), "Platform Engineer");
    await user.click(screen.getByRole("button", { name: /add role/i }));

    const roles = screen.getByRole("list", { name: /target roles/i });
    expect(within(roles).getByDisplayValue("Platform Engineer")).toBeInTheDocument();
    // Nothing is persisted until Save: the page edits a draft.
    expect(patches).toHaveLength(0);
    expect(screen.getByRole("button", { name: /save preferences/i })).toBeInTheDocument();
  });
});

describe("settings — saving", () => {
  it("sends the whole document with the version it was read at", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches, settings: settings({ version: 7 }) }));
    const user = userEvent.setup();
    await renderSettings();

    const discover = await screen.findByLabelText(/jobs to discover per cycle/i);
    await user.clear(discover);
    await user.type(discover, "80");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toMatchObject({
      version: 7,
      limits: { discover: 80, shortlist: 25, prepare: 10, submit: 5 },
    });
    expect(await screen.findByText(/preferences saved/i)).toBeInTheDocument();
  });

  it("keeps a salary floor's currency and cadence in the key it sends", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const egp = await screen.findByLabelText(/minimum salary in egp/i);
    await user.clear(egp);
    await user.type(egp, "55000");
    await user.click(screen.getByLabelText(/egp period/i));
    await user.click(await screen.findByRole("option", { name: "YEAR" }));
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect((patches[0]?.salary_floors as Record<string, number>)["EGP/YEAR"]).toBe(55000);
    // The old key is gone rather than left behind as a second floor: two
    // floors for one currency is a contradiction.
    expect(
      (patches[0]?.salary_floors as Record<string, number>)["EGP/MONTH"],
    ).toBeUndefined();
  });

  it("adds an excluded company to the list and persists it", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    await user.type(await screen.findByLabelText(/^excluded company$/i), "Crowded Corp");
    await user.click(screen.getByRole("button", { name: /add excluded company/i }));
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toMatchObject({
      excluded_companies: { names: ["Crowded Corp"], mode: "substring" },
    });
  });

  it("refuses to save an invalid value before it reaches the API", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const discover = await screen.findByLabelText(/jobs to discover per cycle/i);
    await user.clear(discover);
    await user.type(discover, "900");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    expect(await screen.findByText(/at most 500/i)).toBeInTheDocument();
    expect(patches).toHaveLength(0);
  });
});

/**
 * The save affordance.
 *
 * The page is long enough that the save control and its feedback used to
 * be in different viewports, so the control now sits in a bar pinned to
 * the bottom of the content. Two things about that are worth guarding
 * rather than trusting: the bar is still part of the form — a `div`
 * rendered outside it would need an `onClick` handler to submit at all,
 * which is how a form quietly stops being a form — and the field count
 * travels with the control rather than being stranded at the top of the
 * page where nobody is looking.
 */
describe("settings — the sticky save bar", () => {
  it("keeps the save button inside the form it submits", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    const form = await screen.findByRole("form", { name: /search preferences/i });
    const save = within(form).getByRole("button", { name: /save preferences/i });
    // Native submission, not an `onClick` that calls `requestSubmit()`:
    // the button is a descendant of the form and typed as a submit.
    expect(form).toContainElement(save);
    expect(save).toHaveAttribute("type", "submit");
  });

  it("travels with the field count into the pinned bar", async () => {
    server.use(...settingsHandlers());
    const user = userEvent.setup();
    await renderSettings();

    const form = await screen.findByRole("form", { name: /search preferences/i });
    const discover = await screen.findByLabelText(/jobs to discover per cycle/i);
    await user.clear(discover);
    await user.type(discover, "900");
    await user.click(within(form).getByRole("button", { name: /save preferences/i }));

    const count = await screen.findByText(/1 field\(s\) need attention/i);
    // Containment rather than position: jsdom cannot assert that the bar
    // is pinned, only that the count and the control share it.
    const bar = count.closest(".sticky");
    expect(bar).not.toBeNull();
    // The bar is the pinned one, and it is inside the form so saving
    // still submits the document.
    expect(bar).toHaveClass("sticky", "bottom-0");
    const save = within(bar as HTMLElement).getByRole("button", {
      name: /save preferences/i,
    });
    expect(save).toBeInTheDocument();
    expect(form).toContainElement(bar as HTMLElement);
  });

  it("shows the refusal banner, not only the field count", async () => {
    const patches: SettingsPayload[] = [];
    server.use(
      http.patch("/api/settings", () => {
        // The body is irrelevant to this test; only the refusal and the
        // attempt count are.
        patches.push({} as SettingsPayload);
        return problem(403, "blocked", "Settings are locked while a search is running.", {
          rule: "settings.locked_during_run",
          trace_id: "trace-settings-locked",
        });
      }),
      ...settingsHandlers(),
    );
    const user = userEvent.setup();
    await renderSettings();

    await user.click(await screen.findByRole("button", { name: /save preferences/i }));

    // The count says how many fields need attention; the refusal says why
    // the write was refused. The bar replaces neither.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Settings are locked while a search is running.");
    expect(alert).toHaveTextContent("settings.locked_during_run");
    expect(alert).toHaveTextContent("trace-settings-locked");
    expect(alert.closest(".sticky")).toBeNull();
    expect(patches).toHaveLength(1);
  });
});

describe("settings — optimistic concurrency", () => {
  it("re-reads and retries once with the fresh version on a conflict", async () => {
    const patches: SettingsPayload[] = [];
    let reads = 0;
    server.use(
      http.get("/api/settings", () => {
        reads += 1;
        // A concurrent writer bumps the stored version after the
        // page's first read.
        return HttpResponse.json(settings({ version: reads === 1 ? 7 : 9 }));
      }),
      http.patch("/api/settings", async ({ request }) => {
        const body = (await request.json()) as SettingsPayload;
        patches.push(body);
        if (patches.length === 1) {
          return HttpResponse.json(
            {
              type: "https://job-agent.local/problems/version_conflict",
              title: "Conflict",
              status: 409,
              code: "version_conflict",
              detail: "The stored preferences moved on since you read them.",
            },
            { status: 409 },
          );
        }
        return HttpResponse.json({ ...settings(), ...body, version: 10 });
      }),
      ...settingsHandlers(),
    );
    const user = userEvent.setup();
    await renderSettings();

    await user.click(await screen.findByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[0]?.version).toBe(7);
    // The retry carries the version the API just reported, which is the
    // only version that can succeed.
    expect(patches[1]?.version).toBe(9);
    expect(await screen.findByText(/preferences saved/i)).toBeInTheDocument();
  });

  it("surfaces a second conflict instead of retrying forever", async () => {
    const patches: SettingsPayload[] = [];
    server.use(
      http.patch("/api/settings", async ({ request }) => {
        patches.push((await request.json()) as SettingsPayload);
        return HttpResponse.json(
          {
            type: "https://job-agent.local/problems/version_conflict",
            title: "Conflict",
            status: 409,
            code: "version_conflict",
            detail: "The stored preferences moved on since you read them.",
          },
          { status: 409 },
        );
      }),
      ...settingsHandlers(),
    );
    const user = userEvent.setup();
    await renderSettings();

    await user.click(await screen.findByRole("button", { name: /save preferences/i }));

    // Exactly two attempts: the original and the one retry.
    await waitFor(() => expect(patches).toHaveLength(2));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "The stored preferences moved on since you read them.",
    );
    expect(screen.queryByText(/preferences saved/i)).toBeNull();
  });

  it("names a policy refusal with the rule that refused it", async () => {
    const patches: SettingsPayload[] = [];
    server.use(
      http.patch("/api/settings", () => {
        // The body is irrelevant to this test; only the refusal and the
        // attempt count are.
        patches.push({} as SettingsPayload);
        return problem(403, "blocked", "Settings are locked while a search is running.", {
          rule: "settings.locked_during_run",
          trace_id: "trace-settings-locked",
        });
      }),
      ...settingsHandlers(),
    );
    const user = userEvent.setup();
    await renderSettings();

    await user.click(await screen.findByRole("button", { name: /save preferences/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Settings are locked while a search is running.");
    expect(alert).toHaveTextContent("settings.locked_during_run");
    expect(alert).toHaveTextContent("trace-settings-locked");
    expect(patches).toHaveLength(1);
  });
});

/**
 * The stored factor a candidate arrives with, for the overfetch tests.
 *
 * `SearchLimitsPayload` in `lib/api.ts` declares the four budgets and no
 * multiplier, so the field is written through a cast rather than by
 * widening the shared type: these tests are about the page, and the
 * payload type is not this feature's to change.
 */
function withOverfetchFactor(limits: SettingsResponse["limits"], factor: number) {
  return { ...settings({ limits }), limits: { ...limits, overfetch_factor: factor } };
}

describe("settings — discovery overfetch", () => {
  it("reads a payload with no stored factor as no widening", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    expect(await screen.findByLabelText(/discovery overfetch factor/i)).toHaveValue(1);
  });

  it("shows the stored factor", async () => {
    server.use(
      ...settingsHandlers({
        settings: withOverfetchFactor(
          { discover: 50, shortlist: 25, prepare: 10, submit: 5, overfetch_factor: 1 },
          1.4,
        ),
      }),
    );
    await renderSettings();

    expect(await screen.findByLabelText(/discovery overfetch factor/i)).toHaveValue(1.4);
  });

  it("sends the factor the candidate typed, beside the budgets", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const overfetch = await screen.findByLabelText(/discovery overfetch factor/i);
    await user.clear(overfetch);
    await user.type(overfetch, "1.5");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.limits).toMatchObject({ overfetch_factor: 1.5, discover: 50 });
  });

  it("refuses a factor below one before it reaches the API", async () => {
    // Below 1 the field would ask for fewer postings than the discover
    // cap the candidate set, which is not a smaller budget.
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const overfetch = await screen.findByLabelText(/discovery overfetch factor/i);
    await user.clear(overfetch);
    await user.type(overfetch, "0.5");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    expect(await screen.findByText(/at least 1/i)).toBeInTheDocument();
    expect(patches).toHaveLength(0);
  });

  it("refuses a factor above the ceiling the backend enforces", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const overfetch = await screen.findByLabelText(/discovery overfetch factor/i);
    await user.clear(overfetch);
    await user.type(overfetch, "3");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    expect(await screen.findByText(/at most 2/i)).toBeInTheDocument();
    expect(patches).toHaveLength(0);
  });

  it("explains that paid sources always use the plain cap", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    expect(
      await screen.findByText(/paid sources always use the plain cap/i),
    ).toBeInTheDocument();
  });
});

describe("settings — accessibility", () => {
  it("labels every control in the form", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    const form = await screen.findByRole("form", { name: /search preferences/i });
    const controls = Array.from(
      form.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(
        "input, select, textarea",
      ),
    ).filter((control) => control.type !== "hidden" && control.id !== "");
    expect(controls.length).toBeGreaterThan(10);
    for (const control of controls) {
      const label = control.id ? form.querySelector(`label[for="${control.id}"]`) : null;
      const named = label ?? (control.getAttribute("aria-label") ? control : null);
      expect(named, `control #${control.id} has a label`).not.toBeNull();
    }
  });

  it("groups every checkbox under a real fieldset with a legend", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    const seniority = await screen.findByRole("group", { name: /seniority levels/i });
    expect(within(seniority).getByLabelText(/^senior$/i)).toBeInTheDocument();
  });
});

describe("settings — the instant stop switch", () => {
  it("shows the switch on the running system it reports", async () => {
    server.use(...settingsHandlers());
    await renderSettings();

    const control = await screen.findByRole("switch", {
      name: /stop every application attempt/i,
    });
    expect(control).not.toBeChecked();
    expect(screen.queryByText(/applications are stopped/i)).toBeNull();
  });

  it("turns the stop on and reports the state it comes back in", async () => {
    const writes: Array<{ stopped: boolean }> = [];
    server.use(
      http.patch("/api/settings/system", async ({ request }) => {
        const body = (await request.json()) as { stopped: boolean };
        writes.push(body);
        return HttpResponse.json({
          stopped: body.stopped,
          trigger: body.stopped ? "settings" : null,
          stop_file: "/opt/job-agent/STOP",
          stop_state_file: "var/system/stop.json",
        });
      }),
      ...settingsHandlers(),
    );
    const user = userEvent.setup();
    await renderSettings();

    await user.click(
      await screen.findByRole("switch", { name: /stop every application attempt/i }),
    );

    await waitFor(() => expect(writes).toEqual([{ stopped: true }]));
    const control = await screen.findByRole("switch", {
      name: /stop every application attempt/i,
    });
    expect(control).toBeChecked();
    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent(/applications are stopped/i);
    // The candidate's own toggle is clear about who can undo it.
    expect(banner).toHaveTextContent(/you turned this on/i);
  });

  it("shows a stopped system that the operator stopped, without claiming it can be undone here", async () => {
    server.use(
      http.get("/api/settings/system", () =>
        HttpResponse.json({
          stopped: true,
          trigger: "stop_file",
          stop_file: "/opt/job-agent/STOP",
          stop_state_file: "var/system/stop.json",
        }),
      ),
      ...settingsHandlers(),
    );
    await renderSettings();

    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent(/applications are stopped/i);
    // A switch that could clear someone else's file would be a lie: the
    // banner says so instead.
    expect(banner).toHaveTextContent(/only removing that file clears this one/i);
  });
});

describe("settings — residence eligibility", () => {
  it("sends the country the candidate lives in, upper-cased, with the policy", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const country = await screen.findByLabelText(/country you live in/i);
    await user.clear(country);
    await user.type(country, "eg");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toMatchObject({ eligibility_country: "EG" });
  });

  it("sends null when the field is emptied, which skips the residence check", async () => {
    const patches: SettingsPayload[] = [];
    server.use(
      ...settingsHandlers({
        patches,
        settings: { ...settings(), eligibility_country: "EG" },
      }),
    );
    const user = userEvent.setup();
    await renderSettings();

    const country = await screen.findByLabelText(/country you live in/i);
    expect(country).toHaveValue("EG");
    await user.clear(country);
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]?.eligibility_country).toBeNull();
  });
});

describe("settings — residence eligibility validation", () => {
  it("refuses a one-letter country before it reaches the API", async () => {
    const patches: SettingsPayload[] = [];
    server.use(...settingsHandlers({ patches }));
    const user = userEvent.setup();
    await renderSettings();

    const country = await screen.findByLabelText(/country you live in/i);
    await user.type(country, "e");
    await user.click(screen.getByRole("button", { name: /save preferences/i }));

    expect(await screen.findByText(/exactly two letters/i)).toBeInTheDocument();
    expect(patches).toHaveLength(0);
  });
});
