import { describe, expect, it } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@/test/server";
import { renderAt } from "@/features/applications/test-render";

describe("Server-owned assistant history", () => {
  it("restores messages and sends the next turn to the same thread", async () => {
    const posted: unknown[] = [];
    server.use(
      http.get("*/api/assistant/threads", () =>
        HttpResponse.json([
          {
            id: "server-thread",
            title: "Saved campaign",
            updated_at: "2026-10-17T10:00:00Z",
          },
        ]),
      ),
      http.get("*/api/assistant/threads/server-thread/messages", () =>
        HttpResponse.json([
          { id: "old-user", role: "user", content: "Find Python roles" },
          { id: "old-assistant", role: "assistant", content: "Saved server observation" },
        ]),
      ),
      http.post("*/api/assistant/threads/server-thread/messages", async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({
          id: "reply",
          role: "assistant",
          content: "Read the persisted results",
          tool_calls: [
            {
              call_id: "call-1",
              tool_name: "search_jobs",
              output_result: { matches_found: 1 },
              error: null,
            },
          ],
        });
      }),
    );
    renderAt("/assistant");
    expect(await screen.findByText("Saved server observation")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(
      screen.getByRole("textbox", { name: "Message the search assistant" }),
      "Show results",
    );
    await user.click(screen.getByRole("button", { name: /^Send$/ }));
    expect(await screen.findByText("Read the persisted results")).toBeInTheDocument();
    expect(screen.getByText("Execution receipts (1)")).toBeInTheDocument();
    expect(screen.getByText(/"matches_found": 1/)).toBeInTheDocument();
    expect(posted).toEqual([
      { content: "Show results", role: "user", provenance: "USER_AUTHORITATIVE" },
    ]);
  });
});
