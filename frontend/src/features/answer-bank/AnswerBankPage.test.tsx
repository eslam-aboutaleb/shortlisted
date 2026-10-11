/**
 * The Answer Bank's writes (spec §32).
 *
 * "Save answer" used to close the editor and write nothing, which is
 * the worst shape of a bug: the candidate saw their own new text on
 * screen while every form the bank served went on using the answer they
 * had just replaced.
 *
 * What is pinned here is that an edit is a write and a write is
 * visible — the PATCH reaches the declared path with the field it was
 * given, the list is re-read rather than trusted to remember itself,
 * and a refusal arrives in the API's own words with the editor still
 * open over the text that was refused.
 *
 * The approval rules are not re-asserted here: they belong to the bank's
 * own suite, and an edit that silently approved the answer it was
 * written into would be a violation of §32 whatever the write path
 * looked like. The body below carries the text and nothing else.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import type {
  AnswerBankResponse,
  BankedAnswer,
  TriageListResponse,
  TriageEntry,
} from "@/lib/api";

import { renderAt, waitForRoute } from "@/features/applications/test-render";

function bankedAnswer(overrides: Partial<BankedAnswer> = {}): BankedAnswer {
  return {
    id: "bank-salary",
    canonical_question: "What salary are you looking for?",
    category: "salary",
    answer: "180,000 EGP",
    approved: true,
    needs_adaptation: false,
    source_application_id: null,
    company: null,
    variants: [
      "What are your current compensation expectations?",
      "What salary are you looking for?",
    ],
    ...overrides,
  };
}

function bank(answers: BankedAnswer[]): AnswerBankResponse {
  return { answers };
}

function triageEntry(overrides: Partial<TriageEntry> = {}): TriageEntry {
  return {
    id: "triage-notice",
    question: "What is your notice period?",
    category: "open_ended",
    field_type: "TEXTAREA",
    application_id: "11111111-1111-1111-1111-111111111111",
    created_at: "2026-08-01T09:00:00Z",
    ...overrides,
  };
}

function queue(entries: TriageEntry[]): TriageListResponse {
  return { entries };
}

/** The two reads the page makes on every render. */
function useReads(answers: BankedAnswer[], entries: TriageEntry[]) {
  server.use(
    http.get("/api/answer-bank", () => HttpResponse.json(bank(answers))),
    http.get("/api/answer-bank/triage", () => HttpResponse.json(queue(entries))),
  );
}

describe("answer bank writes", () => {
  it("groups the answers by category, and marks what is reusable", async () => {
    server.use(
      http.get("/api/answer-bank", () =>
        HttpResponse.json(
          bank([
            bankedAnswer(),
            bankedAnswer({
              id: "bank-relocation",
              canonical_question: "Are you open to relocation?",
              category: "relocation",
              variants: ["Are you open to relocation?"],
              answer: "Yes, for the right role",
              approved: false,
            }),
          ]),
        ),
      ),
    );
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    // Two categories, each its own section of the page.
    expect(screen.getByRole("region", { name: "Salary" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Relocation" })).toBeInTheDocument();
    // The stored answer is what a form would send.
    expect(screen.getByText("180,000 EGP")).toBeInTheDocument();
    // And what is reusable is stated, not inferred from a colour.
    expect(screen.getAllByText("Approved")).toHaveLength(1);
    expect(screen.getAllByText("Not approved")).toHaveLength(1);
  });

  it("writes an edited answer with PATCH and re-reads the list", async () => {
    const bodies: unknown[] = [];
    const paths: string[] = [];
    let reads = 0;
    server.use(
      http.get("/api/answer-bank", () => {
        reads += 1;
        return HttpResponse.json(bank([bankedAnswer()]));
      }),
      http.patch("/api/answer-bank/:id", async ({ request, params }) => {
        paths.push(String(params.id));
        bodies.push(await request.json());
        return HttpResponse.json({ ok: true });
      }),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const item = screen.getByText("180,000 EGP").closest("li") as HTMLElement;
    await user.click(within(item).getByRole("button", { name: /edit answer/i }));

    const box = within(item).getByRole("textbox", { name: /^answer$/i });
    await user.clear(box);
    await user.type(box, "195,000 EGP");
    await user.click(within(item).getByRole("button", { name: /save answer/i }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    // The declared path, and a body that carries the answer and nothing
    // else: approval stays the candidate's own act.
    expect(paths).toEqual(["bank-salary"]);
    expect(bodies[0]).toEqual({ answer: "195,000 EGP" });

    // The list is re-read rather than patched in place: what a saved
    // answer means to the bank — approved, needing adaptation, the
    // variants it now covers — is the server's to say, not this row's
    // to guess.
    await waitFor(() => expect(reads).toBeGreaterThan(1));
  });

  it("shows the API's refusal when the edit is refused, and keeps the editor open", async () => {
    // Closing the editor on a refused save is how a candidate loses the
    // text they just wrote, which is the one thing this screen cannot
    // afford to throw away.
    server.use(
      http.get("/api/answer-bank", () => HttpResponse.json(bank([bankedAnswer()]))),
      http.patch("/api/answer-bank/:id", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Answer refused",
            status: 422,
            code: "validation_failed",
            detail: "that answer is still referenced by an application",
            rule: "answer_bank.referenced",
            trace_id: "trace-bank-1",
          },
          { status: 422 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const item = screen.getByText("180,000 EGP").closest("li") as HTMLElement;
    await user.click(within(item).getByRole("button", { name: /edit answer/i }));
    await user.clear(within(item).getByRole("textbox", { name: /^answer$/i }));
    await user.click(within(item).getByRole("button", { name: /save answer/i }));

    const refusal = (
      await screen.findByText(/still referenced by an application/i)
    ).closest("[role='alert']") as HTMLElement;
    expect(refusal).toHaveTextContent(/still referenced by an application/i);
    expect(refusal).toHaveTextContent("trace-bank-1");
    expect(screen.getByRole("button", { name: /save answer/i })).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* The triage queue (plan 27)                                                 */
/* -------------------------------------------------------------------------- */

describe("unanswered question triage", () => {
  it("lists the questions no answer covered, with their shape", async () => {
    useReads(
      [],
      [
        triageEntry(),
        triageEntry({
          id: "triage-salary",
          question: "What are your compensation expectations?",
          category: "salary",
          field_type: "TEXT",
        }),
      ],
    );
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const region = screen.getByRole("region", { name: "Unanswered questions" });
    expect(within(region).getByText("What is your notice period?")).toBeInTheDocument();
    // The question's own category and control, so the candidate can see
    // what they are answering without opening anything.
    expect(within(region).getByText("Salary")).toBeInTheDocument();
    expect(within(region).getByText("Asked as a Text field.")).toBeInTheDocument();
    expect(within(region).getByText("Asked as a Textarea field.")).toBeInTheDocument();
  });

  it("banks a written answer and the entry leaves the queue", async () => {
    const bodies: unknown[] = [];
    const paths: string[] = [];
    let queueReads = 0;
    let bankReads = 0;
    let entries: TriageEntry[] = [triageEntry()];
    server.use(
      http.get("/api/answer-bank", () => {
        bankReads += 1;
        // After banking, the answer is in the bank: the write is
        // visible, not merely acknowledged.
        const answers =
          bankReads > 1
            ? [
                bankedAnswer({
                  id: "bank-notice",
                  canonical_question: "What is your notice period?",
                  category: "open_ended",
                  answer: "One calendar month.",
                  approved: true,
                }),
              ]
            : [];
        return HttpResponse.json(bank(answers));
      }),
      http.get("/api/answer-bank/triage", () => {
        queueReads += 1;
        return HttpResponse.json(queue(entries));
      }),
      http.post("/api/answer-bank/triage/:id/bank", async ({ request, params }) => {
        paths.push(String(params.id));
        bodies.push(await request.json());
        entries = [];
        return HttpResponse.json({
          answer: {
            id: "bank-notice",
            canonical_question: "What is your notice period?",
            category: "open_ended",
            answer: "One calendar month.",
            approved: true,
            needs_adaptation: false,
            source_application_id: null,
            company: null,
            variants: [],
          },
          entry: triageEntry(),
        });
      }),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const region = screen.getByRole("region", { name: "Unanswered questions" });
    await user.click(within(region).getByRole("button", { name: /add to bank/i }));

    const box = within(region).getByRole("textbox", { name: /your answer/i });
    await user.type(box, "One calendar month.");
    await user.click(within(region).getByRole("button", { name: /save to the bank/i }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    // The declared path, and the one field the body carries: the answer
    // is the candidate's own words, and the question is the queue's.
    expect(paths).toEqual(["triage-notice"]);
    expect(bodies[0]).toEqual({ answer: "One calendar month." });

    // The entry leaves the queue - both lists were re-read, not guessed.
    await waitFor(() =>
      expect(screen.getByText("No unanswered questions right now.")).toBeInTheDocument(),
    );
    expect(queueReads).toBeGreaterThan(1);
    // And the answer arrived, approved, in the bank.
    expect(screen.getByText("One calendar month.")).toBeInTheDocument();
    expect(bankReads).toBeGreaterThan(1);
  });

  it("shows the API's refusal when the bank will not take the answer", async () => {
    // An EEO question is not this screen's to override: the backend's
    // reason is shown, and the entry stays in the queue.
    server.use(
      http.get("/api/answer-bank", () => HttpResponse.json(bank([]))),
      http.get("/api/answer-bank/triage", () =>
        HttpResponse.json(
          queue([
            triageEntry({
              question: "Which racial group do you identify with?",
              category: "eeo",
            }),
          ]),
        ),
      ),
      http.post("/api/answer-bank/triage/:id/bank", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Request cannot be processed",
            status: 422,
            code: "permanent",
            detail: "EEO and LEGAL answers are never banked",
            trace_id: "trace-triage-1",
          },
          { status: 422 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const region = screen.getByRole("region", { name: "Unanswered questions" });
    await user.click(within(region).getByRole("button", { name: /add to bank/i }));
    await user.type(
      within(region).getByRole("textbox", { name: /your answer/i }),
      "Prefer not to answer",
    );
    await user.click(within(region).getByRole("button", { name: /save to the bank/i }));

    const refusal = (
      await screen.findByText(/EEO and LEGAL answers are never banked/i)
    ).closest("[role='alert']") as HTMLElement;
    expect(refusal).toHaveTextContent("trace-triage-1");
    // The question is still here: a refusal is a reason to try again.
    expect(
      screen.getByText("Which racial group do you identify with?"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("No unanswered questions right now."),
    ).not.toBeInTheDocument();
  });

  it("refuses an empty answer rather than banking nothing", async () => {
    let banked = 0;
    server.use(
      http.get("/api/answer-bank", () => HttpResponse.json(bank([]))),
      http.get("/api/answer-bank/triage", () =>
        HttpResponse.json(queue([triageEntry()])),
      ),
      http.post("/api/answer-bank/triage/:id/bank", () => {
        banked += 1;
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const region = screen.getByRole("region", { name: "Unanswered questions" });
    await user.click(within(region).getByRole("button", { name: /add to bank/i }));

    // The button is not merely disabled after the fact: with no answer
    // written there is nothing to send, so it cannot be pressed.
    expect(
      within(region).getByRole("button", { name: /save to the bank/i }),
    ).toBeDisabled();
    expect(banked).toBe(0);
  });

  it("says so when there are no unanswered questions", async () => {
    useReads([], []);
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    expect(screen.getByText("No unanswered questions right now.")).toBeInTheDocument();
  });

  it("hides the queue entirely when the API does not serve it", async () => {
    // A 501 there is not a failure worth a screen: a deployment without
    // the queue has no failure log, which is the same as none to triage.
    server.use(
      http.get("/api/answer-bank", () => HttpResponse.json(bank([]))),
      http.get("/api/answer-bank/triage", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Not implemented",
            status: 501,
            code: "not_implemented",
            detail: "the API declares this endpoint but does not implement it yet",
          },
          { status: 501 },
        ),
      ),
    );
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    expect(
      screen.queryByRole("region", { name: "Unanswered questions" }),
    ).not.toBeInTheDocument();
  });
});
