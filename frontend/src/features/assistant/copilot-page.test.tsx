import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderAt } from "@/test/render";

import {
  assistantConversationStorageKey,
  type AssistantConversation,
} from "./conversations";

const WAIT = { timeout: 8_000 };

function seed(conversations: AssistantConversation[]) {
  window.localStorage.setItem(
    assistantConversationStorageKey(),
    JSON.stringify(conversations),
  );
}

function conv(over: Partial<AssistantConversation>): AssistantConversation {
  return {
    id: "local-1",
    threadId: "local-1",
    title: "Seeded chat",
    updatedAt: Date.now(),
    messages: [],
    ...over,
  };
}

const proposal = {
  updates: {
    included_roles: ["ML Engineer"],
    locations: ["Cairo"],
    seniority_levels: ["MID"],
    remote_scope: "global",
  },
  reasoning: "Your CV centres on applied ML.",
  evidence: [{ id: "f1", title: "Built RAG", category: "project" }],
  clarifyingQuestions: ["Which timezone works?"],
};

beforeEach(() => window.localStorage.clear());
afterEach(() => window.localStorage.clear());

async function open() {
  renderAt("/assistant");
  await screen.findByRole("textbox", { name: "Message the search assistant" }, WAIT);
  return userEvent.setup();
}

describe("Search assistant page", () => {
  it("offers starter prompts and an add-your-CV hint on a fresh account", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({
          id: "thread-new",
          title: "x",
          updated_at: "2026-10-17T10:00:00Z",
        }),
      ),
      http.post("*/api/assistant/threads/thread-new/messages", () =>
        HttpResponse.json({ id: "reply-1", role: "assistant", content: "Sure thing" }),
      ),
    );
    const user = await open();
    expect(screen.getByText("Add your CV to personalize search")).toBeInTheDocument();
    expect(
      screen.getByText("What kind of role are you looking for?"),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", {
        name: "Look for jobs in Cairo and nearby remote roles",
      }),
    );
    expect(await screen.findByText("Sure thing", {}, WAIT)).toBeInTheDocument();
    expect(
      screen.getByText("Look for jobs in Cairo and nearby remote roles", {
        selector: "div",
      }),
    ).toBeInTheDocument();
  });

  it("sends on Enter, keeps Shift+Enter as a newline and ignores blank input", async () => {
    const posted: string[] = [];
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({
          id: "thread-2",
          title: "x",
          updated_at: "2026-10-17T10:00:00Z",
        }),
      ),
      http.post("*/api/assistant/threads/thread-2/messages", async ({ request }) => {
        posted.push(((await request.json()) as { content: string }).content);
        return HttpResponse.json({ id: "r2", role: "assistant", content: "Noted" });
      }),
    );
    const user = await open();
    const box = screen.getByRole("textbox", { name: "Message the search assistant" });
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    await user.type(box, "   {Enter}");
    expect(posted).toEqual([]);
    await user.clear(box);
    await user.type(box, "line one{Shift>}{Enter}{/Shift}line two");
    expect(box).toHaveValue("line one\nline two");
    await user.type(box, "{Enter}");
    await screen.findByText("Noted", {}, WAIT);
    expect(posted).toEqual(["line one\nline two"]);
  });

  it("shows the server's message in the thread when the reply fails", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.post("*/api/assistant/threads", () =>
        HttpResponse.json({ detail: "The assistant is offline" }, { status: 503 }),
      ),
    );
    const user = await open();
    await user.type(
      screen.getByRole("textbox", { name: "Message the search assistant" }),
      "Hello{Enter}",
    );
    expect(
      await screen.findByText("The assistant is offline", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("surfaces a history restore failure as a notice", async () => {
    server.use(
      http.get("*/api/assistant/threads", () =>
        HttpResponse.json({ detail: "History is down" }, { status: 500 }),
      ),
    );
    await open();
    expect(await screen.findByText("History is down", {}, WAIT)).toBeInTheDocument();
  });

  it("renders execution receipts including a failed tool call", async () => {
    server.use(
      http.get("*/api/assistant/threads", () =>
        HttpResponse.json([
          { id: "th", title: "Receipts", updated_at: "2026-10-17T10:00:00Z" },
        ]),
      ),
      http.get("*/api/assistant/threads/th/messages", () =>
        HttpResponse.json([
          { id: "sys", role: "system", content: "hidden system note" },
          {
            id: "a1",
            role: "assistant",
            content: "Tried it",
            tool_calls: [
              {
                call_id: "c1",
                tool_name: "search_jobs",
                output_result: null,
                error: "rate limited",
              },
            ],
          },
        ]),
      ),
    );
    await open();
    expect(await screen.findByText("Tried it", {}, WAIT)).toBeInTheDocument();
    expect(screen.queryByText("hidden system note")).not.toBeInTheDocument();
    expect(screen.getByText(/search_jobs — failed: rate limited/)).toBeInTheDocument();
  });

  it("starts a new chat only once the current one has messages, and switches between chats", async () => {
    server.use(http.get("*/api/assistant/threads", () => HttpResponse.json([])));
    seed([
      conv({
        id: "a",
        threadId: "a",
        title: "First chat",
        updatedAt: 2,
        messages: [{ id: "m1", role: "user", content: "alpha question" }],
      }),
      conv({
        id: "b",
        threadId: "b",
        title: "Second chat",
        updatedAt: 1,
        messages: [{ id: "m2", role: "user", content: "beta question" }],
      }),
    ]);
    const user = await open();
    expect(screen.getByText("alpha question")).toBeInTheDocument();
    await user.type(
      screen.getByRole("textbox", { name: "Message the search assistant" }),
      "unsent",
    );
    await user.click(screen.getByRole("listitem", { name: "Second chat" }));
    expect(screen.getByText("beta question")).toBeInTheDocument();
    expect(screen.queryByText("alpha question")).not.toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: "Message the search assistant" }),
    ).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(
      screen.getByText("What kind of role are you looking for?"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New chat" })).toBeDisabled();
  });

  it("deletes the active saved conversation and keeps the others", async () => {
    let deleted = "";
    server.use(
      http.get("*/api/assistant/threads", () =>
        HttpResponse.json([
          { id: "t1", title: "Keep me", updated_at: "2026-10-18T10:00:00Z" },
          { id: "t2", title: "Drop me", updated_at: "2026-10-17T10:00:00Z" },
        ]),
      ),
      http.get("*/api/assistant/threads/:id/messages", ({ params }) =>
        HttpResponse.json([
          {
            id: `m-${String(params.id)}`,
            role: "assistant",
            content: `body ${String(params.id)}`,
          },
        ]),
      ),
      http.delete("*/api/assistant/threads/:id", ({ params }) => {
        deleted = String(params.id);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = await open();
    await screen.findByText("body t1", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete conversation" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete conversation",
      }),
    );
    await waitFor(() => expect(deleted).toBe("t1"));
    expect(await screen.findByText("body t2", {}, WAIT)).toBeInTheDocument();
    expect(screen.queryByText("body t1")).not.toBeInTheDocument();
  });

  it("keeps the conversation and says why when deleting one is refused", async () => {
    server.use(
      http.get("*/api/assistant/threads", () =>
        HttpResponse.json([
          { id: "t1", title: "Keep me", updated_at: "2026-10-18T10:00:00Z" },
        ]),
      ),
      http.get("*/api/assistant/threads/t1/messages", () =>
        HttpResponse.json([{ id: "m", role: "assistant", content: "still here" }]),
      ),
      http.delete("*/api/assistant/threads/t1", () =>
        HttpResponse.json({ detail: "Cannot delete right now" }, { status: 409 }),
      ),
    );
    const user = await open();
    await screen.findByText("still here", {}, WAIT);
    await user.click(screen.getByRole("button", { name: "Delete conversation" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete conversation",
      }),
    );
    expect(
      await screen.findByText("Cannot delete right now", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("still here")).toBeInTheDocument();
  });

  it("deletes all conversations and starts clean", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.delete("*/api/assistant/threads", () => HttpResponse.json({ failed_ids: [] })),
    );
    seed([conv({ messages: [{ id: "m", role: "user", content: "old words" }] })]);
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Delete all conversations" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete all conversations",
      }),
    );
    expect(
      await screen.findByText("What kind of role are you looking for?", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.queryByText("old words")).not.toBeInTheDocument();
  });

  it("refuses to clear history when some conversations could not be deleted", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.delete("*/api/assistant/threads", () =>
        HttpResponse.json({ failed_ids: ["x"] }),
      ),
    );
    seed([conv({ messages: [{ id: "m", role: "user", content: "old words" }] })]);
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Delete all conversations" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete all conversations",
      }),
    );
    expect(
      await screen.findByText(/Some conversations could not be deleted/, {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText("old words")).toBeInTheDocument();
  });

  it("lets the user edit a proposed update, save it, and start discovery", async () => {
    let saved: Record<string, unknown> = {};
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.put("*/api/settings", async ({ request }) => {
        saved = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...saved, version: 2 });
      }),
      http.patch("*/api/settings", async ({ request }) => {
        saved = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...saved, version: 2 });
      }),
      http.post("*/api/search", () => HttpResponse.json({ replayed: false })),
    );
    seed([
      conv({
        messages: [
          { id: "p", role: "assistant", content: "Here is a proposal", proposal },
        ],
      }),
    ]);
    const user = await open();
    const card = await screen.findByRole(
      "region",
      { name: "Proposed search preferences" },
      WAIT,
    );
    expect(within(card).getByText("Your CV centres on applied ML.")).toBeInTheDocument();
    expect(within(card).getByText("Built RAG · project")).toBeInTheDocument();
    expect(within(card).getByText("Which timezone works?")).toBeInTheDocument();
    const roles = within(card).getByLabelText("Target roles");
    await user.clear(roles);
    await user.type(roles, "ML Engineer{Enter}AI Engineer{Enter}ML Engineer");
    await user.click(within(card).getByRole("button", { name: "senior" }));
    await user.click(within(card).getByRole("button", { name: "mid" }));
    await user.selectOptions(within(card).getByLabelText("Remote scope"), "country");
    await user.type(within(card).getByLabelText("Skills and technologies"), "Python");
    await user.type(within(card).getByLabelText("Industries"), "Fintech");
    await user.click(within(card).getByRole("button", { name: "Save preferences" }));
    expect(
      await within(card).findByRole("button", { name: "Saved" }, WAIT),
    ).toBeInTheDocument();
    expect(saved).toMatchObject({
      included_roles: ["ML Engineer", "AI Engineer"],
      locations: ["Cairo"],
      seniority_levels: ["SENIOR"],
      remote_scope: "country",
      technologies: ["Python"],
      industries: ["Fintech"],
    });
    expect(
      await screen.findByText(/Search preferences saved/, {}, WAIT),
    ).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Start discovery" }));
    expect(
      await within(card).findByRole("button", { name: "Discovery started" }, WAIT),
    ).toBeDisabled();
    expect(
      screen.getByText(/Search started\. New matches will appear on Jobs/),
    ).toBeInTheDocument();
    await user.type(within(card).getByLabelText("Locations"), "Giza");
    expect(
      within(card).getByRole("button", { name: "Save preferences" }),
    ).toBeInTheDocument();
  });

  it("reports a replayed discovery run and a failed one", async () => {
    let replay = true;
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.put("*/api/settings", async ({ request }) =>
        HttpResponse.json({ ...((await request.json()) as object), version: 2 }),
      ),
      http.patch("*/api/settings", async ({ request }) =>
        HttpResponse.json({ ...((await request.json()) as object), version: 2 }),
      ),
      http.post("*/api/search", () =>
        replay
          ? HttpResponse.json({ replayed: true })
          : HttpResponse.json({ detail: "Search is blocked" }, { status: 403 }),
      ),
    );
    seed([conv({ messages: [{ id: "p", role: "assistant", content: "x", proposal }] })]);
    const user = await open();
    const card = await screen.findByRole(
      "region",
      { name: "Proposed search preferences" },
      WAIT,
    );
    await user.click(within(card).getByRole("button", { name: "Save preferences" }));
    await user.click(
      await within(card).findByRole("button", { name: "Start discovery" }, WAIT),
    );
    expect(await screen.findByText(/already in progress/, {}, WAIT)).toBeInTheDocument();
    replay = false;
    await user.type(within(card).getByLabelText("Locations"), " ");
    await user.click(within(card).getByRole("button", { name: "Save preferences" }));
    await user.click(
      await within(card).findByRole("button", { name: "Start discovery" }, WAIT),
    );
    expect(await screen.findByText("Search is blocked", {}, WAIT)).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Start discovery" })).toBeEnabled();
  });

  it("shows why preferences could not be saved and keeps the card unsaved", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.put("*/api/settings", () =>
        HttpResponse.json({ detail: "Settings changed elsewhere" }, { status: 409 }),
      ),
      http.patch("*/api/settings", () =>
        HttpResponse.json({ detail: "Settings changed elsewhere" }, { status: 409 }),
      ),
    );
    seed([conv({ messages: [{ id: "p", role: "assistant", content: "x", proposal }] })]);
    const user = await open();
    const card = await screen.findByRole(
      "region",
      { name: "Proposed search preferences" },
      WAIT,
    );
    await user.click(within(card).getByRole("button", { name: "Save preferences" }));
    expect(await screen.findByRole("alert", {}, WAIT)).toHaveTextContent(
      "Settings changed elsewhere",
    );
    expect(
      within(card).queryByRole("button", { name: "Start discovery" }),
    ).not.toBeInTheDocument();
  });

  it("runs a stored command card and keeps its result in the conversation", async () => {
    server.use(http.get("*/api/assistant/threads", () => HttpResponse.json([])));
    seed([
      conv({
        messages: [
          {
            id: "c",
            role: "assistant",
            content: "Opening that",
            command: {
              action: "navigate",
              page: "jobs",
              target_query: null,
              instructions: null,
            },
          },
        ],
      }),
    ]);
    const user = await open();
    await user.click(await screen.findByRole("button", { name: "Open page" }, WAIT));
    await waitFor(() => {
      const stored = JSON.parse(
        window.localStorage.getItem(assistantConversationStorageKey()) ?? "[]",
      ) as AssistantConversation[];
      expect(stored[0]!.messages[0]!.commandResult).toBe("Opening Jobs.");
    }, WAIT);
    expect(
      await screen.findByRole("heading", { name: "Jobs", level: 1 }, WAIT),
    ).toBeInTheDocument();
  });

  it("opens a selected job from a stored command card", async () => {
    server.use(
      http.get("*/api/assistant/threads", () => HttpResponse.json([])),
      http.get("*/api/jobs", () =>
        HttpResponse.json({
          items: [
            {
              id: "job-9",
              title: "ML Engineer",
              company: "Example Labs",
              location: [],
              url: "https://boards.example.test/9",
              apply_url: null,
            },
          ],
          total: 1,
        }),
      ),
    );
    seed([
      conv({
        messages: [
          {
            id: "c",
            role: "assistant",
            content: "Pick one",
            command: {
              action: "open_job",
              page: null,
              target_query: "ml",
              instructions: null,
            },
          },
        ],
      }),
    ]);
    const user = await open();
    await user.click(await screen.findByRole("button", { name: /ML Engineer/ }, WAIT));
    await user.click(screen.getByRole("button", { name: "Open job details" }));
    const storedResult = () =>
      (
        JSON.parse(
          window.localStorage.getItem(assistantConversationStorageKey()) ?? "[]",
        ) as AssistantConversation[]
      )[0]?.messages[0]?.commandResult;
    await waitFor(
      () => expect(storedResult()).toBe("Opening ML Engineer at Example Labs."),
      WAIT,
    );
  });

  it("warns when browser storage is unavailable", async () => {
    server.use(http.get("*/api/assistant/threads", () => HttpResponse.json([])));
    const refuse = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    try {
      renderAt("/assistant");
      expect(
        await screen.findByText(/Browser storage is unavailable/, {}, WAIT),
      ).toBeInTheDocument();
    } finally {
      refuse.mockRestore();
    }
  });
});
