import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { afterEach, beforeAll, describe, expect, it } from "vitest";
import { server } from "@/test/server";
import type { ActivityOperation } from "@/lib/api";
import { ActivityPage } from "./ActivityPage";

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());

const op = (over: Partial<ActivityOperation>): ActivityOperation => ({
  operation_id: "op_1",
  tool: "search_jobs",
  state: "succeeded",
  terminal: true,
  created_at: "2026-11-29T20:00:00Z",
  updated_at: "2026-11-29T20:02:00Z",
  progress: {},
  error_code: null,
  ...over,
});

function setup(operations: ActivityOperation[] | object) {
  server.use(http.get("/api/activity", () => HttpResponse.json(operations)));
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <ActivityPage />
    </QueryClientProvider>,
  );
}

describe("ActivityPage", () => {
  it("shows an empty state", async () => {
    setup({ operations: [] });
    expect(await screen.findByText("Nothing yet")).toBeInTheDocument();
  });

  it("describes a search by its query, round and qualifying count", async () => {
    setup({
      operations: [
        op({
          state: "running",
          terminal: false,
          progress: {
            query: "machine learning engineer",
            round: 2,
            target: 10,
            qualifying_total: 1,
          },
        }),
      ],
    });
    const list = await screen.findByRole("list", { name: "Recent operations" });
    expect(list).toHaveTextContent("Job search");
    expect(list).toHaveTextContent(
      '"machine learning engineer" · round 2 · 1 of 10 qualifying',
    );
    expect(list).toHaveTextContent("Running");
  });

  it("shows the error code of an unclear outcome", async () => {
    setup({
      operations: [op({ state: "uncertain", error_code: "uncertain_outcome" })],
    });
    expect(await screen.findByText("(uncertain_outcome)")).toBeInTheDocument();
    expect(screen.getByText("Outcome unclear")).toBeInTheDocument();
  });

  it("falls back to the tool name for an unknown tool", async () => {
    setup({ operations: [op({ tool: "future_tool" })] });
    expect(await screen.findByText("future_tool")).toBeInTheDocument();
  });

  it("reports a malformed response", async () => {
    setup({});
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
