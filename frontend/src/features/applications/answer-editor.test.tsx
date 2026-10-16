/**
 * Editing an answer (spec §41, §16).
 *
 * The rule under test is attribution: an answer the candidate
 * typed is theirs, and the screen must stop calling it the CV's
 * or the model's the moment it is edited. The evidence a
 * generated answer was written from is shown *while* editing, so
 * a correction is made against what the answer actually claimed
 * rather than against a bare text box.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";

import {
  answer,
  answersResponse,
  applicationDetail,
  reviewHandlers,
  reviewPlan,
  type RecordedRequest,
} from "./msw";
import { renderAt, waitForRoute } from "./test-render";

/** One stored answer to edit, plus a plan whose other fields are settled. */
const STORED = answersResponse("app-1", [
  answer({
    id: "a-why",
    field_id: "f-why",
    question_text: "Why this role",
    value: "Your payments pipeline matches this team's billing work.",
    origin: "GENERATED",
    edited_by_user: false,
  }),
]);

async function openReview() {
  renderAt("/applications/app-1/review");
  await waitForRoute(/Senior Backend Engineer/i);
  const table = await screen.findByRole("table", {
    name: /application fields/i,
  });
  return table;
}

describe("answer editor", () => {
  it("keeps each field's own text when the editor moves to another row", async () => {
    // The editor seeded its value once, and the component it rendered
    // was not keyed by field, so opening a second row kept the first
    // row's draft on screen under the wrong heading — and then PATCHed
    // it to the second row's answer id.
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        answers: answersResponse("app-1", [
          answer({
            id: "a-why",
            field_id: "f-why",
            question_text: "Why this role",
            value: "Your payments pipeline matches this team's billing work.",
            origin: "GENERATED",
            edited_by_user: false,
          }),
          answer({
            id: "a-role",
            field_id: "f-role",
            question_text: "Current title",
            value: "Backend Engineer",
            origin: "RESUME",
            edited_by_user: false,
          }),
        ]),
        recorded,
      }),
    );
    const user = userEvent.setup();
    const table = await openReview();

    const why = within(table).getByText("Why this role").closest("tr")!;
    await user.click(within(why).getByRole("button", { name: /^edit/i }));
    const editor = screen.getByRole("textbox", { name: /your answer/i });
    await user.clear(editor);
    // Left unsaved on purpose: the every-answer-is-editable screen lets a
    // candidate wander, and a draft in one field must not follow them.
    await user.type(editor, "I want the billing work.");

    const title = within(table).getByText("Current title").closest("tr")!;
    await user.click(within(title).getByRole("button", { name: /^edit/i }));

    const moved = screen.getByRole("region", { name: /edit current title/i });
    const movedBox = within(moved).getByRole("textbox", { name: /your answer/i });
    expect(movedBox).toHaveValue("Backend Engineer");

    await user.clear(movedBox);
    await user.type(movedBox, "Backend Engineering Lead");
    await user.click(within(moved).getByRole("button", { name: /save answer/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      method: "PATCH",
      path: "/api/applications/app-1/answers/a-role",
      body: { value: "Backend Engineering Lead" },
    });
  });

  it("binds a refusal that names the field to the textarea it is about", async () => {
    // `ApiProblem` parses the 422's `errors[]` into `fieldErrors`. A
    // message that names the field only helps if it is reachable from
    // the control it is about, so the textarea carries the
    // `aria-describedby` link rather than a paragraph floating above it.
    server.use(
      http.patch("/api/applications/:id/answers/:answerId", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "One answer was refused",
            status: 422,
            code: "validation_failed",
            detail: "one answer was refused",
            errors: [
              {
                field: "f-why",
                message: "This answer is locked by the vendor.",
                type: "locked",
              },
            ],
          },
          { status: 422 },
        ),
      ),
      ...reviewHandlers({ answers: STORED, recorded: [] }),
    );
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Why this role").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    await user.type(screen.getByRole("textbox", { name: /your answer/i }), "edited");
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    const box = screen.getByRole("textbox", { name: /your answer/i });
    expect(box).toHaveAttribute("aria-invalid", "true");
    const describedBy = box.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toHaveTextContent(
      /this answer is locked by the vendor/i,
    );
    // The backend's own detail is still shown, unedited, beside it.
    expect(screen.getByText(/one answer was refused/i)).toBeInTheDocument();
  });

  it("shows the evidence a generated answer was written from", async () => {
    server.use(...reviewHandlers({ answers: STORED }));
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Why this role").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));

    const evidence = await screen.findByRole("region", {
      name: /evidence this answer was generated from/i,
    });
    // Each evidence line names the fact and quotes the passage it
    // was extracted from, so the derivation is checkable rather
    // than asserted.
    const items = within(evidence)
      .getAllByRole("listitem")
      .map((item) => item.textContent ?? "");
    expect(items).toHaveLength(4);
    expect(items[0]).toContain("Backend Engineer");
    expect(items[0]).toContain("Python/FastAPI experience");
    expect(items[1]).toContain("RAG project");
    expect(items[2]).toContain("GCP experience");
    // The job description is half the derivation and is named as such.
    expect(items[3]).toBe("Job requirements");
  });

  it("persists an edit with PATCH and marks the answer as the candidate's", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ answers: STORED, recorded }));
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Why this role").closest("tr")!;
    // Before: the model's claim, attributed as generated.
    expect(within(row).getByText("Generated")).toBeInTheDocument();
    expect(within(row).getByText(/^Generated from:/)).toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    const editor = screen.getByRole("textbox", { name: /your answer/i });
    await user.clear(editor);
    await user.type(editor, "I want the billing work.");
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({
      method: "PATCH",
      path: "/api/applications/app-1/answers/a-why",
      body: { value: "I want the billing work." },
    });

    // After: the value stands as the candidate's, and no longer
    // claims the model's derivation.
    await waitFor(() => {
      const updated = within(table).getByText("Why this role").closest("tr")!;
      expect(within(updated).getByText(/^you$/i)).toBeInTheDocument();
      expect(within(updated).getByText("I want the billing work.")).toBeInTheDocument();
    });
    const updated = within(table).getByText("Why this role").closest("tr")!;
    expect(within(updated).getByText("Typed by you")).toBeInTheDocument();
    expect(within(updated).queryByText(/^Generated from:/)).toBeNull();
    expect(within(updated).queryByText("Generated")).toBeNull();
  });

  it("shows an inline error and sends nothing when a required answer is blank", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ answers: STORED, recorded }));
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Desired salary").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    // Scoped to the editor: the page also shows a readiness alert,
    // and an alert that cannot be told apart from another alert is
    // not an error message.
    const editor = screen.getByRole("region", {
      name: /edit desired salary/i,
    });
    expect(await within(editor).findByRole("alert")).toHaveTextContent(
      /this question is required/i,
    );
    expect(recorded).toEqual([]);
    // The editor stays open with the problem in view.
    expect(within(editor).getByRole("textbox", { name: /your answer/i })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
  });

  it("saves a field the planner never stored as a draft, since there is no id to patch", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ answers: STORED, recorded }));
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Desired salary").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    const editor = screen.getByRole("textbox", { name: /your answer/i });
    await user.type(editor, "220000 EGP per year");
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    await waitFor(() => expect(recorded).toHaveLength(1));
    expect(recorded[0]).toMatchObject({ method: "PUT" });
    expect(recorded[0]!.body).toMatchObject({
      answers: { "f-salary": "220000 EGP per year" },
    });
    await waitFor(() => {
      const saved = within(table).getByText("Desired salary").closest("tr")!;
      expect(within(saved).getByText("220000 EGP per year")).toBeInTheDocument();
    });
  });

  it("shows the server's reason when the save is refused, and keeps the editor open", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        answers: STORED,
        recorded,
        patchRefusal: {
          status: 422,
          code: "permanent",
          detail: "the answer for field f-why is locked by the vendor",
        },
      }),
    );
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Why this role").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    await user.type(screen.getByRole("textbox", { name: /your answer/i }), "edited");
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    const editor = screen.getByRole("region", { name: /edit why this role/i });
    expect(await within(editor).findByRole("alert")).toHaveTextContent(
      /the answer for field f-why is locked by the vendor/i,
    );
    expect(
      within(editor).getByRole("textbox", { name: /your answer/i }),
    ).toBeInTheDocument();
    // The row still shows the stored value, not the failed edit.
    const unchanged = within(table).getByText("Why this role").closest("tr")!;
    expect(within(unchanged).getByText("Generated")).toBeInTheDocument();
  });

  it("leaves the answer unchanged when the editor is cancelled", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(...reviewHandlers({ answers: STORED, recorded }));
    const user = userEvent.setup();
    const table = await openReview();

    const row = within(table).getByText("Why this role").closest("tr")!;
    await user.click(within(row).getByRole("button", { name: /^edit/i }));
    await user.type(screen.getByRole("textbox", { name: /your answer/i }), "discard me");
    await user.click(screen.getByRole("button", { name: /cancel edit/i }));

    await waitFor(() =>
      expect(screen.queryByRole("textbox", { name: /your answer/i })).toBeNull(),
    );
    expect(recorded).toEqual([]);
    const unchanged = within(table).getByText("Why this role").closest("tr")!;
    expect(within(unchanged).getByText("Generated")).toBeInTheDocument();
  });

  it("closes an answer's readiness requirement only once it is the candidate's", async () => {
    const recorded: RecordedRequest[] = [];
    server.use(
      ...reviewHandlers({
        detail: applicationDetail({
          plan: reviewPlan({
            fields: [
              {
                field_id: "f-salary",
                label: "Desired salary",
                kind: "TEXT",
                required: true,
                category: "salary",
                answer: "250000 EGP per year",
                origin: "GENERATED_FROM_CV_AND_JD",
                confidence: 0.4,
                evidence_ids: [],
                resume_id: null,
                options: [],
                step_index: 0,
                section: null,
                note: null,
                draft: "",
              },
            ],
          }),
        }),
        answers: answersResponse("app-1", []),
        recorded,
      }),
    );
    const user = userEvent.setup();
    await openReview();

    const submit = screen.getByRole("button", { name: /submit application/i });
    // A generated salary is not the candidate's, so the checklist
    // refuses even though the field is answered.
    expect(submit).toBeDisabled();
    const panel = screen.getByRole("region", { name: /application readiness/i });
    expect(within(panel).getByText(/must be yours/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /edit desired salary/i }));
    await user.click(screen.getByRole("button", { name: /save answer/i }));

    // The candidate's own answer satisfies it, so the checklist
    // stops objecting - and only then.
    await waitFor(() => {
      const settled = screen.getByRole("region", {
        name: /application readiness/i,
      });
      expect(within(settled).queryByText(/must be yours/i)).toBeNull();
    });
  });
});
