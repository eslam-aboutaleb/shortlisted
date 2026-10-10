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
import type { AnswerBankResponse, BankedAnswer } from "@/lib/api";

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
