import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { server } from "@/test/server";
import type { DomainEvent } from "@/lib/events";
import type { ActionableWorkItem } from "@/lib/api";
import { AttentionIndicator, WorkItems } from "./WorkItems";

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());

const stream = vi.hoisted(() => ({
  onEvent: null as null | ((event: DomainEvent) => void),
}));
vi.mock("@/lib/events", () => ({
  useEventStream: (options: { onEvent: typeof stream.onEvent }) => {
    stream.onEvent = options.onEvent;
    return { state: "reconnecting", lastEvent: { name: "discovery.run_started" } };
  },
}));

const item: ActionableWorkItem = {
  id: "persisted-intervention-v1",
  kind: "NEEDS_ANSWER",
  run_id: null,
  application_id: "owned-app",
  job_id: "owned-job",
  status: "open",
  required_actor: "CANDIDATE",
  action_url: "/applications/owned-app/review?field_id=notice",
  created_at: "2026-10-27T00:00:00Z",
  reason_code: "unanswered_required_field",
  company: "Employer",
  job_title: "Engineer",
};

function setup(items: ActionableWorkItem[] = [], invalid = false) {
  let current = items;
  let reads = 0;
  server.use(
    http.get("/api/work-items", () => {
      reads += 1;
      return HttpResponse.json(
        invalid
          ? {}
          : {
              items: current,
              open_count: current.length,
              has_more: false,
              next_cursor: null,
            },
      );
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AttentionIndicator />
      <WorkItems />
    </QueryClientProvider>,
  );
  return {
    client,
    reads: () => reads,
    replace: (items: ActionableWorkItem[]) => {
      current = items;
    },
  };
}

describe("persisted work attention", () => {
  it("keeps navigation usable when optional attention data is malformed", async () => {
    const state = setup([], true);
    await waitFor(() =>
      expect(state.client.getQueryState(["work-items"])?.status).toBe("error"),
    );
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("stays quiet for history, routine SSE and transport reconnects", async () => {
    const state = setup();
    await waitFor(() => expect(state.reads()).toBe(1));
    act(() => {
      for (let i = 0; i < 100; i++)
        stream.onEvent?.({
          name: "jobs.discovered",
          occurred_at: "",
          candidate_id: "",
          payload: {},
        });
    });
    expect(screen.queryByText(/Agent:/)).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByText(/Paused|Running|reconnecting/)).toBeNull();
    expect(state.reads()).toBe(1);
  });
  it("duplicates only refetch the same subject, and resolution removes its action", async () => {
    const state = setup([item]);
    const link = await screen.findByRole("link", { name: "Answer question" });
    expect(link).toHaveAttribute("href", item.action_url);
    act(() => {
      for (let i = 0; i < 3; i++)
        stream.onEvent?.({
          name: "application.needs_input",
          occurred_at: "",
          candidate_id: "",
          payload: {},
        });
    });
    await waitFor(() => expect(state.reads()).toBeGreaterThan(1));
    expect(screen.getAllByRole("link", { name: "Answer question" })).toHaveLength(1);
    expect(screen.getByRole("status")).toHaveTextContent("1 item needs your review");
    state.replace([]);
    await act(async () => {
      await state.client.invalidateQueries({ queryKey: ["work-items"] });
    });
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "Answer question" })).toBeNull(),
    );
    expect(screen.queryByRole("status")).toBeNull();
  });
});
