import { beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

const thread = {
  id: "thread-1",
  title: "Saved search",
  updated_at: "2026-10-17T12:00:00Z",
  metadata: {},
};
const saved = [
  {
    id: "old",
    thread_id: "thread-1",
    role: "assistant",
    content: "Saved server observation",
    tool_calls: [],
    created_at: "2026-10-17T12:00:00Z",
  },
];
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  server.use(
    http.get("*/api/campaigns", () => HttpResponse.json([])),
    http.get("*/api/assistant/threads", () => HttpResponse.json([thread])),
    http.get("*/api/assistant/threads/thread-1/messages", () => HttpResponse.json(saved)),
    http.get("*/api/assistant/capabilities", () =>
      HttpResponse.json([
        {
          name: "prepare_application",
          description: "Prepare an application for review",
          state: "available",
        },
        { name: "voice", description: "Voice input", state: "unavailable" },
      ]),
    ),
  );
});
async function showWorkspace() {
  renderAt("/workspace");
  await waitForRoute("Agent Workspace");
  await screen.findByText("Saved server observation");
}

describe("Workspace evidence and recovery", () => {
  it("restores owned history without inventing a campaign brief or connected providers", async () => {
    await showWorkspace();
    expect(screen.getByText("Saved server observation")).toBeInTheDocument();
    expect(screen.queryByText("Staff_Fullstack_2026.pdf")).not.toBeInTheDocument();
    expect(screen.queryByText("Providers Ready")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Voice input unavailable" }),
    ).toBeDisabled();
  });
  it("renders the exact preparation receipt without converting prose into a submission", async () => {
    const posted: unknown[] = [];
    server.use(
      http.post("*/api/assistant/threads/thread-1/messages", async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({
          id: "reply",
          role: "assistant",
          content: "Your receipt mentions CAPTCHA and salary; tailor after review.",
          tool_calls: [
            {
              call_id: "real-call",
              tool_name: "prepare_application",
              status: "COMPLETED",
              output_result: {
                status: "prepared",
                application_id: "app-owned",
                submitted: false,
              },
            },
          ],
        });
      }),
    );
    await showWorkspace();
    const user = userEvent.setup();
    await user.type(
      screen.getByRole("textbox", { name: "Message the assistant" }),
      "Prepare the role",
    );
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(
      "Your receipt mentions CAPTCHA and salary; tailor after review.",
    );
    expect(posted).toEqual([
      { content: "Prepare the role", role: "user", provenance: "USER_AUTHORITATIVE" },
    ]);
    await user.click(screen.getByText("Execution receipts (1)"));
    expect(screen.getByText(/"application_id": "app-owned"/)).toBeInTheDocument();
    expect(screen.queryByText("Submission Confirmed")).not.toBeInTheDocument();
    expect(screen.queryByText(/Stripe|Datadog|Vercel/)).not.toBeInTheDocument();
    expect(screen.queryByText("Intervention Needed")).not.toBeInTheDocument();
  });
  it("retains unsent text and shows errors when a reply cannot be received", async () => {
    server.use(
      http.post("*/api/assistant/threads/thread-1/messages", () => HttpResponse.error()),
    );
    await showWorkspace();
    const user = userEvent.setup();
    const input = screen.getByRole("textbox", { name: "Message the assistant" });
    await user.type(input, "Do not lose this draft");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByRole("alert");
    expect(input).toHaveValue("Do not lose this draft");
  });
  it("shows server capabilities in a keyboard-accessible dialog", async () => {
    await showWorkspace();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Capabilities" }));
    await screen.findByRole("dialog");
    expect(await screen.findByText("Voice input")).toBeInTheDocument();
    expect(screen.queryByText("Direct Email Application Relay")).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});
