/**
 * The questions the agent hands back to the candidate when it cannot verify
 * an answer from the CV (an UNKNOWN_QUESTION pause).
 *
 * The agent must not guess: each unknown question becomes a typed control,
 * the run only continues once every required one is answered, and the answers
 * go to the server exactly as the candidate gave them.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { server } from "@/test/server";
import type { StartResponse } from "@/lib/api";

import {
  applicationDetail,
  field,
  reviewHandlers,
  reviewPlan,
  type RecordedRequest,
} from "./msw";
import { renderAt, waitForRoute } from "./test-render";

const WAIT = { timeout: 8_000 };

const FIELDS = [
  field({ field_id: "q-text", label: "Notice period details", kind: "TEXT" }),
  field({
    field_id: "q-check",
    label: "Do you consent to a background check",
    kind: "CHECKBOX",
  }),
  field({
    field_id: "q-multi",
    label: "Which regions can you work in",
    kind: "MULTISELECT",
    options: ["EMEA", "APAC"],
    required: false,
    category: "work_authorization",
  }),
  field({
    field_id: "q-select",
    label: "Preferred team",
    kind: "SELECT",
    options: ["Platform", "Data"],
  }),
  field({ field_id: "q-file", label: "Upload a portfolio", kind: "FILE" }),
];

function paused(
  reason: string,
  fieldIds: unknown = FIELDS.map((f) => f.field_id),
): StartResponse {
  return applicationDetail({
    status: "BLOCKED",
    pause: {
      kind: "ENGINE_DETECTED",
      reason,
      prompt: "The agent needs you",
      resume_token: "token-9",
      step_index: 1,
      url: "https://vendor.example/apply",
      context: { field_ids: fieldIds },
    },
    plan: reviewPlan({ fields: FIELDS }),
  });
}

async function open(detail: StartResponse, recorded: RecordedRequest[] = []) {
  server.use(...reviewHandlers({ recorded, detail }));
  const user = userEvent.setup();
  renderAt("/applications/app-1/browser");
  await waitForRoute("Browser Automation");
  const panel = await screen.findByRole(
    "region",
    { name: /user action required/i },
    WAIT,
  );
  return { user, panel, recorded };
}

describe("Browser view questions for the candidate", () => {
  it("renders a typed control per question and skips file and unknown kinds", async () => {
    const { panel } = await open(paused("UNKNOWN_QUESTION"));
    const group = within(panel).getByLabelText("Questions for you");
    expect(within(group).getByLabelText(/Notice period details/)).toBeInstanceOf(
      HTMLTextAreaElement,
    );
    expect(
      within(group).getByRole("group", { name: /background check/ }),
    ).toBeInTheDocument();
    expect(
      within(group).getByRole("group", { name: /Which regions/ }),
    ).toBeInTheDocument();
    expect(within(group).getByLabelText(/Preferred team/)).toBeInstanceOf(
      HTMLSelectElement,
    );
    expect(within(group).queryByText(/Upload a portfolio/)).not.toBeInTheDocument();
    expect(within(group).getAllByText(/required/).length).toBeGreaterThan(0);
    expect(within(group).getByText("work authorization · optional")).toBeInTheDocument();
    expect(
      within(panel).getByText(/an answer to a question the agent does not know/),
    ).toBeInTheDocument();
  });

  it("keeps Save disabled until every required question has an answer, then sends them as given", async () => {
    const { user, panel, recorded } = await open(paused("UNKNOWN_QUESTION"));
    const save = within(panel).getByRole("button", { name: "Save answers and continue" });
    expect(save).toBeDisabled();
    await user.type(
      within(panel).getByLabelText(/Notice period details/),
      "  Two months ",
    );
    expect(save).toBeDisabled();
    await user.click(within(panel).getByRole("radio", { name: "No" }));
    expect(save).toBeDisabled();
    await user.selectOptions(within(panel).getByLabelText(/Preferred team/), "Data");
    expect(save).toBeEnabled();
    await user.click(within(panel).getByRole("checkbox", { name: "EMEA" }));
    await user.click(within(panel).getByRole("checkbox", { name: "APAC" }));
    await user.click(within(panel).getByRole("checkbox", { name: "EMEA" }));
    await user.click(save);
    await waitFor(
      () => expect(recorded.some((c) => c.path.endsWith("/resume"))).toBe(true),
      WAIT,
    );
    const sent = recorded.find((c) => c.path.endsWith("/resume"))!;
    expect(sent.body).toMatchObject({
      token: "token-9",
      answers: {
        "q-text": "  Two months ",
        "q-check": "no",
        "q-select": "Data",
        "q-multi": JSON.stringify(["APAC"]),
      },
    });
  });

  it("treats a whitespace-only answer as no answer", async () => {
    const { user, panel } = await open(paused("UNKNOWN_QUESTION", ["q-text"]));
    await user.type(within(panel).getByLabelText(/Notice period details/), "   ");
    expect(
      within(panel).getByRole("button", { name: "Save answers and continue" }),
    ).toBeDisabled();
  });

  it("requires at least one choice for a required multi-select", async () => {
    const detail = paused("UNKNOWN_QUESTION", ["q-multi"]);
    detail.plan.fields = [
      field({
        field_id: "q-multi",
        label: "Which regions",
        kind: "MULTISELECT",
        options: ["EMEA", "APAC"],
      }),
    ];
    const { user, panel } = await open(detail);
    const save = within(panel).getByRole("button", { name: "Save answers and continue" });
    expect(save).toBeDisabled();
    await user.click(within(panel).getByRole("checkbox", { name: "EMEA" }));
    expect(save).toBeEnabled();
    await user.click(within(panel).getByRole("checkbox", { name: "EMEA" }));
    expect(save).toBeDisabled();
  });

  it("offers to inspect the form first, then drops that button once the browser is open", async () => {
    const { user, panel, recorded } = await open(paused("UNKNOWN_QUESTION", ["q-text"]));
    await user.click(
      within(panel).getByRole("button", { name: "Inspect the form in browser" }),
    );
    await waitFor(
      () => expect(recorded.some((c) => c.path.endsWith("/pause"))).toBe(true),
      WAIT,
    );
    await waitFor(
      () =>
        expect(
          within(panel).queryByRole("button", { name: "Inspect the form in browser" }),
        ).not.toBeInTheDocument(),
      WAIT,
    );
  });

  it("ignores field ids that are missing, not strings, or not in the form", async () => {
    const { panel } = await open(
      paused("UNKNOWN_QUESTION", ["q-text", 7, "no-such-field"]),
    );
    expect(within(panel).getAllByRole("textbox")).toHaveLength(1);
    expect(within(panel).getByLabelText(/Notice period details/)).toBeInTheDocument();
    expect(within(panel).queryByRole("radio")).not.toBeInTheDocument();
  });

  it("asks nothing when the pause carries no field list", async () => {
    const { panel } = await open(paused("UNKNOWN_QUESTION", "not-a-list"));
    expect(within(panel).queryByLabelText("Questions for you")).not.toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: /continue in browser/i }),
    ).toBeInTheDocument();
  });

  it("tells the candidate to sign in themselves and never to share a password", async () => {
    const { panel } = await open(paused("LOGIN_REQUIRED", []));
    expect(within(panel).getByText(/Do not paste passwords/)).toBeInTheDocument();
    expect(within(panel).getByText(/you to sign in/)).toBeInTheDocument();
  });

  it.each([
    ["MFA_REQUIRED", /a multi-factor code/],
    ["CAPTCHA_DETECTED", /a CAPTCHA/],
    ["CREDENTIALS_MISSING", /credentials it does not have/],
    ["SOMETHING_NEW_HAPPENED", /something new happened/],
  ])("words the %s interrupt for a person", async (reason, phrase) => {
    const { panel } = await open(paused(reason, []));
    expect(within(panel).getByText(phrase)).toBeInTheDocument();
  });
});
