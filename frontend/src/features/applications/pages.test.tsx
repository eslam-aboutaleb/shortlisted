/**
 * Answer Bank, Profile and Resumes.
 *
 * Three pages, one test file, because they share the thing that
 * matters: each one shows what the system holds and where it came
 * from, and each one renders the API's own refusal rather than
 * an empty state that would read as "you have nothing".
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";

import { CAREER_FACTS, PROFILE, RESUMES, problem } from "@/features/applications/msw";
import type { BankedAnswer } from "@/lib/api";
import { renderAt, waitForRoute } from "./test-render";

const BANK: BankedAnswer[] = [
  {
    id: "bank-auth",
    canonical_question: "Are you authorized to work in this country?",
    category: "work_authorization",
    answer: "Yes, I am authorized to work in Egypt without sponsorship.",
    approved: true,
    needs_adaptation: false,
    source_application_id: "app-1",
    company: "Example Inc",
    variants: [
      "Are you legally authorized to work in the United States?",
      "Do you now or will you require visa sponsorship?",
    ],
  },
  {
    id: "bank-salary",
    canonical_question: "What are your salary expectations?",
    category: "salary",
    answer: "220000 EGP per year.",
    approved: false,
    needs_adaptation: true,
    source_application_id: null,
    company: null,
    variants: [],
  },
];

function bankHandlers(bank: BankedAnswer[] = BANK) {
  return [http.get("/api/answer-bank", () => HttpResponse.json({ answers: bank }))];
}

describe("answer bank page", () => {
  it("groups approved and unapproved answers by category", async () => {
    server.use(...bankHandlers());
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    const auth = await screen.findByRole("region", {
      name: /work authorization/i,
    });
    expect(
      within(auth).getByText(/are you authorized to work in this country/i),
    ).toBeInTheDocument();
    expect(within(auth).getByText("Approved")).toBeInTheDocument();

    const salary = screen.getByRole("region", { name: /^salary$/i });
    // An answer the candidate has not approved says so, and says it
    // needs adapting - it is not silently usable.
    expect(within(salary).getByText("Not approved")).toBeInTheDocument();
    expect(within(salary).getByText(/needs adapting/i)).toBeInTheDocument();
  });

  it("shows the question variants one answer covers", async () => {
    server.use(...bankHandlers());
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    await user.click(await screen.findByText(/2 question variants this answer covers/i));
    expect(
      screen.getByText(/are you legally authorized to work in the united states/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/do you now or will you require visa sponsorship/i),
    ).toBeInTheDocument();
  });

  it("approves and deletes an answer through the API", async () => {
    const calls: string[] = [];
    server.use(
      ...bankHandlers(),
      http.patch("/api/answer-bank/:id", ({ params }) => {
        calls.push(`PATCH ${String(params.id)}`);
        return HttpResponse.json({ ok: true });
      }),
      http.delete("/api/answer-bank/:id", ({ params }) => {
        calls.push(`DELETE ${String(params.id)}`);
        return HttpResponse.json({ ok: true });
      }),
    );
    const user = userEvent.setup();
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    await user.click(await screen.findByRole("button", { name: /approve answer/i }));
    await waitFor(() => expect(calls).toContain("PATCH bank-salary"));
    await user.click(screen.getAllByRole("button", { name: /delete answer/i })[0]!);
    await waitFor(() => expect(calls).toContain("DELETE bank-auth"));
  });

  it("says the bank is not available yet rather than quietly empty", async () => {
    server.use(
      http.get("/api/answer-bank", () =>
        problem(
          501,
          "not_implemented",
          "GET /api/answer-bank is declared but not yet implemented.",
        ),
      ),
    );
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    // Both facts: the endpoint does not exist, and therefore the
    // bank holds nothing. Reporting only the second would read as a
    // fact about the candidate.
    expect(
      screen.getByRole("heading", { name: /not available yet/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/declared but not yet implemented/i)).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /no saved answers yet/i }),
    ).toBeInTheDocument();
  });

  it("announces an unhealthy API rather than rendering as normal", async () => {
    server.use(
      ...bankHandlers(),
      http.get(
        "/api/health/ready",
        () =>
          new HttpResponse("<html>502 Bad Gateway</html>", {
            status: 502,
            headers: { "content-type": "text/html" },
          }),
      ),
    );
    renderAt("/answer-bank");
    await waitForRoute("Answer Bank");

    // The page's own data still loads, so the notice adds to the
    // page rather than replacing it.
    // The readiness notice arrives on its own async check, after the page's
    // own data has settled. The default 1s findBy timeout is tight when the
    // whole suite runs at once, so this one waits explicitly rather than
    // failing on a loaded machine.
    expect(
      await screen.findByText(/the api is not healthy/i, undefined, {
        timeout: 5000,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText(/returned 502 with a non-JSON body/i)).toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: /work authorization/i }),
    ).toBeInTheDocument();
  });
});

describe("profile page", () => {
  it("shows the extracted details", async () => {
    server.use(
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/profile/facts", () => HttpResponse.json(CAREER_FACTS)),
    );
    renderAt("/profile");
    await waitForRoute("Profile");

    const details = await screen.findByRole("region", {
      name: /your details/i,
    });
    expect(within(details).getByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(details).getByText("Cairo, Egypt")).toBeInTheDocument();
  });

  it("shows every career fact with the passage it came from", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/profile/facts", () => HttpResponse.json(CAREER_FACTS)),
    );
    renderAt("/profile");
    await waitForRoute("Profile");

    const employment = await screen.findByRole("region", {
      name: /employment facts/i,
    });
    expect(
      within(employment).getByText(/owned the payments pipeline/i),
    ).toBeInTheDocument();
    expect(within(employment).getByText("Used on applications")).toBeInTheDocument();

    await user.click(within(employment).getAllByText(/where this came from/i)[0]!);
    expect(
      within(employment).getByText(/Experience: “python\/fastapi experience”/i),
    ).toBeInTheDocument();
  });

  it("marks a fact that may never be sent on an application", async () => {
    server.use(
      http.get("/api/profile", () => HttpResponse.json(PROFILE)),
      http.get("/api/profile/facts", () =>
        HttpResponse.json([
          {
            ...CAREER_FACTS[0]!,
            id: "fact-private",
            title: "Salary history",
            allowed_for_application: false,
          },
        ]),
      ),
    );
    renderAt("/profile");
    await waitForRoute("Profile");

    expect(await screen.findByText("Never sent")).toBeInTheDocument();
  });

  it("names the reason the profile could not be loaded", async () => {
    server.use(
      http.get("/api/profile", () =>
        problem(
          404,
          "not_found",
          "No profile has been extracted yet. Upload your CV first.",
        ),
      ),
      http.get("/api/profile/facts", () => HttpResponse.json([])),
    );
    renderAt("/profile");
    await waitForRoute("Profile");

    expect(await screen.findByText(/upload your cv first/i)).toBeInTheDocument();
  });
});

describe("resumes page", () => {
  it("lists every resume with its kind and size", async () => {
    server.use(http.get("/api/resumes", () => HttpResponse.json(RESUMES)));
    renderAt("/resumes");
    await waitForRoute("Resumes");

    const original = (await screen.findByText("Original CV")).closest("li")!;
    // The kind is stated in words, not left to the label to imply.
    expect(within(original).getByText("Your original upload")).toBeInTheDocument();
    expect(within(original).getByText(/1 KB/)).toBeInTheDocument();
    // Deriving a variant preserves the original; the existing API accepts
    // only original uploads as the source of that derivation.
    expect(within(original).getByText(/immutable/i)).toBeInTheDocument();
    expect(
      within(original).getByRole("textbox", { name: /new version name/i }),
    ).toBeInTheDocument();

    const variant = screen.getByText("Backend focus").closest("li")!;
    expect(within(variant).queryByRole("textbox")).toBeNull();
  });

  it("creates a named version of a resume", async () => {
    const calls: Array<{ id: string; label: string }> = [];
    server.use(
      http.get("/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("/api/resumes/:id/versions", async ({ request, params }) => {
        const body = (await request.json()) as { label: string };
        calls.push({ id: String(params.id), label: body.label });
        return HttpResponse.json({ ...RESUMES[1]!, label: body.label });
      }),
    );
    const user = userEvent.setup();
    renderAt("/resumes");
    await waitForRoute("Resumes");

    const original = (await screen.findByText("Original CV")).closest("li")!;
    const input = within(original).getByRole("textbox", {
      name: /new version name/i,
    });
    await user.type(input, "Payments focus");
    await user.click(within(original).getByRole("button", { name: /create version/i }));

    await waitFor(() =>
      expect(calls).toEqual([{ id: RESUMES[0]!.id, label: "Payments focus" }]),
    );
  });

  it("refuses an unnamed version instead of creating a blank one", async () => {
    const calls: string[] = [];
    server.use(
      http.get("/api/resumes", () => HttpResponse.json(RESUMES)),
      http.post("/api/resumes/:id/versions", () => {
        calls.push("POST");
        return HttpResponse.json(RESUMES[1] ?? RESUMES[0]);
      }),
    );
    const user = userEvent.setup();
    renderAt("/resumes");
    await waitForRoute("Resumes");

    const original = (await screen.findByText("Original CV")).closest("li")!;
    await user.click(within(original).getByRole("button", { name: /create version/i }));

    expect(await within(original).findByRole("alert")).toHaveTextContent(
      /name the version/i,
    );
    expect(calls).toEqual([]);
  });

  it("says the resumes could not be loaded", async () => {
    server.use(
      http.get("/api/resumes", () =>
        problem(500, "internal_error", "The stored resumes could not be read."),
      ),
    );
    renderAt("/resumes");
    await waitForRoute("Resumes");

    expect(
      await screen.findByText(/the stored resumes could not be read/i),
    ).toBeInTheDocument();
  });
});
