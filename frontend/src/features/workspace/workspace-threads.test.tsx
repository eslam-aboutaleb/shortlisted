import { beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

const WAIT = { timeout: 8_000 };

const T1 = {
  id: "t1",
  title: "First thread",
  updated_at: "2026-10-18T12:00:00Z",
  metadata: {},
};
const T2 = {
  id: "t2",
  title: "Second thread",
  updated_at: "2026-10-17T12:00:00Z",
  metadata: {},
};

function message(id: string, thread: string, content: string, role = "assistant") {
  return {
    id,
    thread_id: thread,
    role,
    content,
    tool_calls: [],
    created_at: "2026-10-17T12:00:00Z",
    metadata: {},
  };
}

function seed(
  threads: unknown[],
  bodies: Record<string, string> = { t1: "body one", t2: "body two" },
) {
  server.use(
    http.get("*/api/campaigns", () => HttpResponse.json([])),
    http.get("*/api/assistant/threads", () => HttpResponse.json(threads)),
    http.get("*/api/assistant/threads/:id/messages", ({ params }) => {
      const id = String(params.id);
      return HttpResponse.json(id in bodies ? [message(`m-${id}`, id, bodies[id]!)] : []);
    }),
  );
}

async function show() {
  renderAt("/workspace");
  await waitForRoute("Agent Workspace");
  return userEvent.setup();
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe("Workspace conversations", () => {
  it("opens the most recent conversation and switches to another on request", async () => {
    seed([T1, T2]);
    const user = await show();
    expect(await screen.findByText("body one", {}, WAIT)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "First thread" })).toHaveAttribute(
      "aria-current",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Second thread" }));
    expect(await screen.findByText("body two", {}, WAIT)).toBeInTheDocument();
    expect(screen.queryByText("body one")).not.toBeInTheDocument();
    expect(sessionStorage.length).toBeGreaterThan(0);
  });

  it("restores the conversation the user last selected in this session", async () => {
    seed([T1, T2]);
    const user = await show();
    await user.click(await screen.findByRole("button", { name: "Second thread" }, WAIT));
    await screen.findByText("body two", {}, WAIT);
    document.body.innerHTML = "";
    renderAt("/workspace");
    expect(await screen.findByText("body two", {}, WAIT)).toBeInTheDocument();
  });

  it("creates a new conversation and selects it", async () => {
    let created = 0;
    seed([T1]);
    server.use(
      http.post("*/api/assistant/threads", () => {
        created += 1;
        return HttpResponse.json({
          id: "t-new",
          title: "New Chat",
          updated_at: "2026-10-19T12:00:00Z",
          metadata: {},
        });
      }),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "New conversation" }));
    await waitFor(() => expect(created).toBe(1), WAIT);
    await waitFor(
      () => expect(screen.queryByText("body one")).not.toBeInTheDocument(),
      WAIT,
    );
  });

  it("says so when a new conversation could not be created", async () => {
    seed([T1]);
    server.use(
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({ detail: "no" }, { status: 500 }),
      ),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "New conversation" }));
    expect(
      await screen.findByText(
        "The conversation could not be created. Try again.",
        {},
        WAIT,
      ),
    ).toBeInTheDocument();
  });

  it("deletes only the selected conversation after confirmation", async () => {
    let deleted = "";
    let remaining = [T1, T2];
    seed(remaining);
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json(remaining)),
      http.delete("*/api/assistant/threads/:id", ({ params }) => {
        deleted = String(params.id);
        remaining = remaining.filter((t) => t.id !== deleted);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete conversation" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete this conversation?")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Delete permanently" }));
    await waitFor(() => expect(deleted).toBe("t1"), WAIT);
    expect(await screen.findByText("body two", {}, WAIT)).toBeInTheDocument();
  });

  it("keeps everything and says why when deleting one conversation is refused", async () => {
    seed([T1]);
    server.use(
      http.delete("*/api/assistant/threads/t1", () =>
        HttpResponse.json({ detail: "Cannot delete right now" }, { status: 409 }),
      ),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete conversation" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete permanently",
      }),
    );
    expect(
      await screen.findByText("Cannot delete right now", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("body one")).toBeInTheDocument();
  });

  it("can cancel the deletion dialog without deleting", async () => {
    let deletes = 0;
    seed([T1]);
    server.use(
      http.delete("*/api/assistant/threads/t1", () => {
        deletes += 1;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete all conversations" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete all conversations?")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(
      () => expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
      WAIT,
    );
    expect(deletes).toBe(0);
  });

  it("deletes all conversations and shows the empty state", async () => {
    let remaining = [T1, T2];
    seed(remaining);
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json(remaining)),
      http.delete("*/api/assistant/threads", () => {
        remaining = [];
        return HttpResponse.json({ failed_ids: [] });
      }),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete all conversations" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete permanently",
      }),
    );
    expect(
      await screen.findByText(/Describe your target roles/, {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.queryByText("body one")).not.toBeInTheDocument();
  });

  it("refuses to report success when some conversations could not be deleted", async () => {
    seed([T1]);
    server.use(
      http.delete("*/api/assistant/threads", () =>
        HttpResponse.json({ failed_ids: ["t1"] }),
      ),
    );
    const user = await show();
    await screen.findByText("body one", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete all conversations" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete permanently",
      }),
    );
    expect(
      await screen.findByText(/Some conversations could not be deleted/, {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("body one")).toBeInTheDocument();
  });

  it("starts a conversation from the first message when none exists", async () => {
    const posted: string[] = [];
    seed([]);
    server.use(
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({
          id: "t-first",
          title: "Hello there",
          updated_at: "2026-10-19T12:00:00Z",
          metadata: {},
        }),
      ),
      http.post("*/api/assistant/threads/t-first/messages", async ({ request }) => {
        posted.push(((await request.json()) as { content: string }).content);
        return HttpResponse.json({
          ...message("reply", "t-first", "Welcome"),
          metadata: { user_message_id: "u1" },
        });
      }),
    );
    const user = await show();
    await user.type(
      await screen.findByRole("textbox", { name: "Message the assistant" }, WAIT),
      "Hello there",
    );
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(await screen.findByText("Welcome", {}, WAIT)).toBeInTheDocument();
    expect(posted).toEqual(["Hello there"]);
    expect(screen.getByText("Hello there", { selector: "p" })).toBeInTheDocument();
  });

  it("keeps the draft for the new thread when the very first reply fails", async () => {
    seed([]);
    server.use(
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({
          id: "t-first",
          title: "Hi",
          updated_at: "2026-10-19T12:00:00Z",
          metadata: {},
        }),
      ),
      http.post("*/api/assistant/threads/t-first/messages", () => HttpResponse.error()),
    );
    const user = await show();
    await user.type(
      await screen.findByRole("textbox", { name: "Message the assistant" }, WAIT),
      "Keep me",
    );
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(await screen.findByRole("alert", {}, WAIT)).toHaveTextContent(
      /reply could not be received/,
    );
    expect(
      localStorage.getItem(
        Object.keys(localStorage).find((k) => k.includes(":draft:t-first")) ?? "",
      ),
    ).toBe("Keep me");
  });

  it("offers a retry when history or messages cannot be loaded", async () => {
    let failThreads = true;
    seed([T1]);
    server.use(
      http.get("*/api/assistant/threads", () =>
        failThreads
          ? HttpResponse.json({ detail: "down" }, { status: 500 })
          : HttpResponse.json([T1]),
      ),
    );
    const user = await show();
    expect(await screen.findByText(/History unavailable/, {}, WAIT)).toBeInTheDocument();
    failThreads = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("body one", {}, WAIT)).toBeInTheDocument();
  });

  it("offers a retry when the messages of a conversation cannot be loaded", async () => {
    let failMessages = true;
    seed([T1]);
    server.use(
      http.get("*/api/assistant/threads/t1/messages", () =>
        failMessages
          ? HttpResponse.json({ detail: "down" }, { status: 500 })
          : HttpResponse.json([message("m", "t1", "back again")]),
      ),
    );
    const user = await show();
    expect(
      await screen.findByText(/Messages could not be loaded/, {}, WAIT),
    ).toBeInTheDocument();
    failMessages = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("back again", {}, WAIT)).toBeInTheDocument();
  });

  it("summarises saved preferences and how many providers passed diagnostics", async () => {
    seed([T1]);
    server.use(
      http.get("*/api/connections", () =>
        HttpResponse.json([
          {
            service_type: "a",
            enabled: true,
            status: "connected",
            last_tested_at: "2026-10-17T10:00:00Z",
          },
          { service_type: "b", enabled: true, status: "connected", last_tested_at: null },
          {
            service_type: "c",
            enabled: false,
            status: "connected",
            last_tested_at: "2026-10-17T10:00:00Z",
          },
        ]),
      ),
      http.get("*/api/settings", () =>
        HttpResponse.json({
          version: 4,
          included_roles: ["ML Engineer", "AI Engineer"],
          locations: ["Cairo"],
          excluded_companies: { names: ["Acme"], mode: "exact" },
        }),
      ),
    );
    await show();
    expect(
      await screen.findByText("Roles: ML Engineer, AI Engineer", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("Locations: Cairo")).toBeInTheDocument();
    expect(screen.getByText(/Excluded employers:/)).toHaveTextContent("Acme");
    expect(screen.getByText(/Preferences version 4/)).toBeInTheDocument();
    expect(
      await screen.findByText("1 providers passed diagnostics", {}, WAIT),
    ).toBeInTheDocument();
  });

  it("says when connection status or preferences are unavailable", async () => {
    seed([T1]);
    server.use(
      http.get("*/api/connections", () =>
        HttpResponse.json({ detail: "x" }, { status: 500 }),
      ),
      http.get("*/api/settings", () =>
        HttpResponse.json({ detail: "x" }, { status: 500 }),
      ),
    );
    await show();
    expect(
      await screen.findByText("Connection status unavailable", {}, WAIT),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("Search preferences unavailable", {}, WAIT),
    ).toBeInTheDocument();
  });
});
