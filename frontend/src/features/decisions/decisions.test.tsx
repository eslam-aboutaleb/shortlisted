import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { server } from "@/test/server";
import type { UserDecision } from "@/lib/api";
import { DecisionsPage } from "./DecisionsPage";

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());

function setup(initial: UserDecision[]) {
  let store = [...initial];
  const puts: unknown[] = [];
  const deletes: string[] = [];
  server.use(
    http.get("/api/decisions", () => HttpResponse.json({ decisions: store })),
    http.put("/api/decisions", async ({ request }) => {
      const body = (await request.json()) as UserDecision;
      puts.push(body);
      const saved = { ...body, decided_at: "2026-11-29T20:00:00Z" };
      store = [saved, ...store];
      return HttpResponse.json(saved);
    }),
    http.delete("/api/decisions", ({ request }) => {
      const url = new URL(request.url);
      deletes.push(`${url.searchParams.get("kind")}:${url.searchParams.get("subject")}`);
      store = store.filter((d) => d.subject !== url.searchParams.get("subject"));
      return HttpResponse.json({ removed: true });
    }),
  );
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <DecisionsPage />
    </QueryClientProvider>,
  );
  return { puts, deletes };
}

const clera: UserDecision = {
  kind: "exclude_company",
  subject: "Clera",
  reason: "already applied",
  decided_at: "2026-11-28T10:00:00Z",
};

describe("DecisionsPage", () => {
  it("shows an empty state when nothing was decided", async () => {
    setup([]);
    expect(await screen.findByText("No decisions yet")).toBeInTheDocument();
  });

  it("groups decisions by kind and shows the reason", async () => {
    setup([clera, { kind: "skip", subject: "job-9", reason: null, decided_at: null }]);
    const excluded = await screen.findByRole("region", { name: "Excluded companies" });
    expect(excluded).toHaveTextContent("Clera");
    expect(excluded).toHaveTextContent("already applied");
    expect(screen.getByRole("region", { name: "Skipped postings" })).toHaveTextContent(
      "job-9",
    );
  });

  it("excludes a company with an optional reason", async () => {
    const { puts } = setup([]);
    await screen.findByText("No decisions yet");
    await userEvent.type(screen.getByLabelText("Company"), "  Acme  ");
    await userEvent.type(screen.getByLabelText("Reason (optional)"), "slow replies");
    await userEvent.click(screen.getByRole("button", { name: "Exclude company" }));
    await waitFor(() =>
      expect(puts).toEqual([
        { kind: "exclude_company", subject: "Acme", reason: "slow replies" },
      ]),
    );
    expect(
      await screen.findByRole("region", { name: "Excluded companies" }),
    ).toHaveTextContent("Acme");
  });

  it("will not submit a blank company", async () => {
    setup([]);
    await screen.findByText("No decisions yet");
    expect(screen.getByRole("button", { name: "Exclude company" })).toBeDisabled();
  });

  it("undoes a decision", async () => {
    const { deletes } = setup([clera]);
    await userEvent.click(await screen.findByRole("button", { name: "Undo Clera" }));
    await waitFor(() => expect(deletes).toEqual(["exclude_company:Clera"]));
    expect(await screen.findByText("No decisions yet")).toBeInTheDocument();
  });

  it("names the problem when decisions cannot be read", async () => {
    server.use(http.get("/api/decisions", () => HttpResponse.json({}, { status: 500 })));
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <DecisionsPage />
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
