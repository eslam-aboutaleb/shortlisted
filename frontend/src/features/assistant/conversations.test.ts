import { afterEach, describe, expect, it, vi } from "vitest";

import {
  assistantConversationStorageKey,
  compactTitle,
  createAssistantConversation,
  isAssistantCommand,
  readAssistantConversations,
  writeAssistantConversations,
  type AssistantConversation,
} from "./conversations";

const KEY = "test.assistant.history";

const proposal = {
  updates: { included_roles: ["ML Engineer"], remote_scope: "global" },
  reasoning: "Matches the CV",
  evidence: [{ id: "f1", title: "Built RAG", category: "project" }],
  clarifyingQuestions: ["Which timezone?"],
};

function conversation(over: Partial<AssistantConversation> = {}): AssistantConversation {
  return {
    id: "c1",
    threadId: "t1",
    title: "Saved",
    updatedAt: 100,
    messages: [{ id: "m1", role: "user", content: "hello" }],
    ...over,
  };
}

afterEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

describe("assistant conversation storage", () => {
  it("scopes the storage key to the signed-in candidate", () => {
    expect(assistantConversationStorageKey()).toMatch(
      /^job-agent\.assistant-history\.v1\./,
    );
  });

  it("creates an empty conversation whose thread id is its own id", () => {
    const created = createAssistantConversation();
    expect(created.threadId).toBe(created.id);
    expect(created.messages).toEqual([]);
    expect(created.title).toBe("New conversation");
  });

  it("round-trips conversations newest first", () => {
    expect(
      writeAssistantConversations(KEY, [
        conversation({ id: "old", updatedAt: 1 }),
        conversation({ id: "new", updatedAt: 9 }),
      ]),
    ).toBe(true);
    expect(readAssistantConversations(KEY).map((c) => c.id)).toEqual(["new", "old"]);
  });

  it("keeps only the 15 most recent conversations and 80 messages each", () => {
    const many = Array.from({ length: 20 }, (_, index) =>
      conversation({
        id: `c${index}`,
        updatedAt: index,
        messages: Array.from({ length: 90 }, (__, n) => ({
          id: `m${n}`,
          role: "user" as const,
          content: "x".repeat(2_500),
        })),
      }),
    );
    writeAssistantConversations(KEY, many);
    const read = readAssistantConversations(KEY);
    expect(read).toHaveLength(15);
    expect(read[0]!.id).toBe("c19");
    expect(read[0]!.messages).toHaveLength(80);
    expect(read[0]!.messages[0]!.content).toHaveLength(2_000);
  });

  it("truncates a stored command result", () => {
    writeAssistantConversations(KEY, [
      conversation({
        messages: [
          { id: "m", role: "assistant", content: "ok", commandResult: "r".repeat(3_000) },
        ],
      }),
    ]);
    expect(readAssistantConversations(KEY)[0]!.messages[0]!.commandResult).toHaveLength(
      2_000,
    );
  });

  it("restores proposals, commands, links and error flags that are well formed", () => {
    const command = {
      action: "shortlist_job",
      page: null,
      target_query: "ml",
      instructions: null,
    };
    window.localStorage.setItem(
      KEY,
      JSON.stringify([
        {
          ...conversation(),
          messages: [
            {
              id: "a",
              role: "assistant",
              content: "x",
              proposal,
              command,
              commandResult: "done",
              commandLink: { label: "Open", href: "/applications/app_1/review" },
              error: true,
            },
          ],
        },
      ]),
    );
    const message = readAssistantConversations(KEY)[0]!.messages[0]!;
    expect(message.proposal).toEqual(proposal);
    expect(message.command).toEqual(command);
    expect(message.commandResult).toBe("done");
    expect(message.commandLink?.href).toBe("/applications/app_1/review");
    expect(message.error).toBe(true);
  });

  it("drops malformed proposals, commands and links instead of rendering them", () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify([
        {
          ...conversation(),
          messages: [
            {
              id: "a",
              role: "assistant",
              content: "x",
              proposal: { ...proposal, updates: { included_roles: [1] } },
              command: { action: "delete_everything", page: null },
              commandLink: { label: "Open", href: "https://evil.example/x" },
            },
            { id: "b", role: "system", content: "bad role" },
            { id: 3, role: "user", content: "bad id" },
            "not a message",
          ],
        },
        { id: "no-thread" },
        "not a conversation",
      ]),
    );
    const read = readAssistantConversations(KEY);
    expect(read).toHaveLength(1);
    const [message, ...rest] = read[0]!.messages;
    expect(rest).toEqual([]);
    expect(message).toEqual({ id: "a", role: "assistant", content: "x" });
  });

  it("treats missing, corrupt and non-array storage as empty history", () => {
    expect(readAssistantConversations(KEY)).toEqual([]);
    window.localStorage.setItem(KEY, "{not json");
    expect(readAssistantConversations(KEY)).toEqual([]);
    window.localStorage.setItem(KEY, JSON.stringify({ a: 1 }));
    expect(readAssistantConversations(KEY)).toEqual([]);
  });

  it("reports false when the browser refuses the write", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    expect(writeAssistantConversations(KEY, [conversation()])).toBe(false);
  });
});

describe("proposal validation", () => {
  const stored = (p: unknown) => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify([
        {
          ...conversation(),
          messages: [{ id: "a", role: "assistant", content: "", proposal: p }],
        },
      ]),
    );
    return readAssistantConversations(KEY)[0]!.messages[0]!.proposal;
  };
  it("rejects non-object, non-string remote scope and malformed evidence", () => {
    expect(stored("nope")).toBeUndefined();
    expect(stored({ ...proposal, updates: "x" })).toBeUndefined();
    expect(stored({ ...proposal, updates: { remote_scope: 3 } })).toBeUndefined();
    expect(stored({ ...proposal, updates: { locations: "Cairo" } })).toBeUndefined();
    expect(stored({ ...proposal, evidence: [{ id: "f" }] })).toBeUndefined();
    expect(stored({ ...proposal, clarifyingQuestions: [1] })).toBeUndefined();
    expect(stored({ ...proposal, reasoning: 1 })).toBeUndefined();
  });
});

describe("assistant command validation", () => {
  const base = { page: null, target_query: null, instructions: null };
  it("requires a page only for navigation", () => {
    expect(isAssistantCommand({ ...base, action: "navigate", page: "jobs" })).toBe(true);
    expect(isAssistantCommand({ ...base, action: "navigate" })).toBe(false);
    expect(isAssistantCommand({ ...base, action: "navigate", page: "nowhere" })).toBe(
      false,
    );
    expect(isAssistantCommand({ ...base, action: "start_discovery", page: "jobs" })).toBe(
      false,
    );
    expect(isAssistantCommand({ ...base, action: "start_discovery" })).toBe(true);
  });
  it("requires a non-blank target for every job action", () => {
    for (const action of [
      "open_job",
      "shortlist_job",
      "mark_not_interested",
      "prepare_application",
      "auto_fill_application",
      "rate_resume",
      "tailor_resume",
    ]) {
      expect(isAssistantCommand({ ...base, action })).toBe(false);
      expect(isAssistantCommand({ ...base, action, target_query: "  " })).toBe(false);
      expect(isAssistantCommand({ ...base, action, target_query: "ml" })).toBe(true);
    }
  });
  it("bounds the target and the instructions", () => {
    const action = "tailor_resume";
    expect(isAssistantCommand({ ...base, action, target_query: "x".repeat(121) })).toBe(
      false,
    );
    expect(
      isAssistantCommand({
        ...base,
        action,
        target_query: "ml",
        instructions: "y".repeat(501),
      }),
    ).toBe(false);
    expect(isAssistantCommand(null)).toBe(false);
    expect(isAssistantCommand([])).toBe(false);
  });
});

describe("compactTitle", () => {
  it("collapses whitespace, truncates long titles and names an empty one", () => {
    expect(compactTitle("  find   remote\nroles ")).toBe("find remote roles");
    expect(compactTitle("a".repeat(60))).toBe(`${"a".repeat(39)}…`);
    expect(compactTitle("   ")).toBe("New conversation");
  });
});
