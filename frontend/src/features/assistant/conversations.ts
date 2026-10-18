import type { ToolCallReceipt } from "@/lib/api";
import { getSession } from "@/lib/auth";
import type { SearchSettings } from "@/lib/api";

export type AssistantAction =
  | "navigate"
  | "start_discovery"
  | "open_job"
  | "shortlist_job"
  | "mark_not_interested"
  | "prepare_application"
  | "auto_fill_application"
  | "rate_resume"
  | "tailor_resume";

export type AssistantPage =
  | "dashboard"
  | "jobs"
  | "applications"
  | "analytics"
  | "profile"
  | "resumes"
  | "answer-bank"
  | "settings";

export interface AssistantCommand {
  readonly action: AssistantAction;
  readonly page: AssistantPage | null;
  readonly target_query: string | null;
  readonly instructions: string | null;
}

export type PreferenceUpdates = Partial<
  Pick<
    SearchSettings,
    | "included_roles"
    | "locations"
    | "remote_scope"
    | "seniority_levels"
    | "technologies"
    | "industries"
  >
>;

export interface PreferenceProposal {
  updates: PreferenceUpdates;
  reasoning: string;
  evidence: Array<{ id: string; title: string; category: string }>;
  clarifyingQuestions: string[];
}

export interface AssistantChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  proposal?: PreferenceProposal;
  command?: AssistantCommand;
  toolCalls?: ToolCallReceipt[];
  commandResult?: string;
  commandLink?: { label: string; href: string };
  error?: boolean;
}

export interface AssistantConversation {
  id: string;
  threadId: string;
  title: string;
  updatedAt: number;
  messages: AssistantChatMessage[];
}

const STORAGE_VERSION = 1;
const MAX_CONVERSATIONS = 15;
const MAX_STORED_MESSAGES = 80;
const MAX_MESSAGE_CHARS = 2_000;

/** Keep each candidate's conversations in their own browser-local history. */
export function assistantConversationStorageKey(): string {
  const candidateId = getSession().candidate_id ?? "local";
  return `job-agent.assistant-history.v${STORAGE_VERSION}.${candidateId}`;
}

export function createAssistantConversation(): AssistantConversation {
  const id = createId();
  return {
    id,
    threadId: id,
    title: "New conversation",
    updatedAt: Date.now(),
    messages: [],
  };
}

export function readAssistantConversations(key: string): AssistantConversation[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .flatMap((value): AssistantConversation[] => {
        if (!isRecord(value)) return [];
        const { id, threadId, title, updatedAt, messages } = value;
        if (
          typeof id !== "string" ||
          typeof threadId !== "string" ||
          typeof title !== "string" ||
          typeof updatedAt !== "number" ||
          !Array.isArray(messages)
        ) {
          return [];
        }
        return [
          {
            id: id.slice(0, 128),
            threadId: threadId.slice(0, 128),
            title: title.slice(0, 80),
            updatedAt,
            messages: messages
              .flatMap((message): AssistantChatMessage[] => {
                if (!isRecord(message)) return [];
                if (
                  typeof message.id !== "string" ||
                  (message.role !== "user" && message.role !== "assistant") ||
                  typeof message.content !== "string"
                ) {
                  return [];
                }
                return [
                  {
                    id: message.id.slice(0, 128),
                    role: message.role,
                    content: message.content.slice(0, MAX_MESSAGE_CHARS),
                    ...(isProposal(message.proposal)
                      ? { proposal: message.proposal }
                      : {}),
                    ...(isAssistantCommand(message.command)
                      ? { command: message.command }
                      : {}),
                    ...(typeof message.commandResult === "string"
                      ? {
                          commandResult: message.commandResult.slice(
                            0,
                            MAX_MESSAGE_CHARS,
                          ),
                        }
                      : {}),
                    ...(isCommandLink(message.commandLink)
                      ? { commandLink: message.commandLink }
                      : {}),
                    ...(message.error === true ? { error: true } : {}),
                  },
                ];
              })
              .slice(-MAX_STORED_MESSAGES),
          },
        ];
      })
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, MAX_CONVERSATIONS);
  } catch {
    return [];
  }
}

export function writeAssistantConversations(
  key: string,
  conversations: readonly AssistantConversation[],
): boolean {
  if (typeof window === "undefined") return false;
  try {
    const bounded = [...conversations]
      .map((conversation) => ({
        ...conversation,
        title: conversation.title.slice(0, 80),
        messages: conversation.messages.slice(-MAX_STORED_MESSAGES).map((message) => ({
          ...message,
          content: message.content.slice(0, MAX_MESSAGE_CHARS),
          ...(message.commandResult
            ? { commandResult: message.commandResult.slice(0, MAX_MESSAGE_CHARS) }
            : {}),
        })),
      }))
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, MAX_CONVERSATIONS);
    window.localStorage.setItem(key, JSON.stringify(bounded));
    return true;
  } catch {
    // Private browsing or a full storage quota should not make chat unusable.
    return false;
  }
}

function isProposal(value: unknown): value is PreferenceProposal {
  if (!isRecord(value)) return false;
  const updates = value.updates;
  if (!isRecord(updates)) return false;
  const listFields = [
    "included_roles",
    "locations",
    "seniority_levels",
    "technologies",
    "industries",
  ] as const;
  if (
    listFields.some(
      (field) =>
        field in updates &&
        (!Array.isArray(updates[field]) ||
          !(updates[field] as unknown[]).every((item) => typeof item === "string")),
    )
  ) {
    return false;
  }
  if ("remote_scope" in updates && typeof updates.remote_scope !== "string") {
    return false;
  }
  return (
    typeof value.reasoning === "string" &&
    Array.isArray(value.evidence) &&
    value.evidence.every(
      (item) =>
        isRecord(item) &&
        typeof item.id === "string" &&
        typeof item.title === "string" &&
        typeof item.category === "string",
    ) &&
    Array.isArray(value.clarifyingQuestions) &&
    value.clarifyingQuestions.every((item) => typeof item === "string")
  );
}

export function isAssistantCommand(value: unknown): value is AssistantCommand {
  if (!isRecord(value)) return false;
  const actions: readonly AssistantAction[] = [
    "navigate",
    "start_discovery",
    "open_job",
    "shortlist_job",
    "mark_not_interested",
    "prepare_application",
    "auto_fill_application",
    "rate_resume",
    "tailor_resume",
  ];
  const pages: readonly AssistantPage[] = [
    "dashboard",
    "jobs",
    "applications",
    "analytics",
    "profile",
    "resumes",
    "answer-bank",
    "settings",
  ];
  if (
    typeof value.action === "string" &&
    actions.includes(value.action as AssistantAction) &&
    (value.page === null ||
      (typeof value.page === "string" && pages.includes(value.page as AssistantPage))) &&
    (value.target_query === null ||
      (typeof value.target_query === "string" && value.target_query.length <= 120)) &&
    (value.instructions === null ||
      (typeof value.instructions === "string" && value.instructions.length <= 500))
  ) {
    const action = value.action as AssistantAction;
    if (action === "navigate") return value.page !== null;
    if (value.page !== null) return false;
    if (
      [
        "shortlist_job",
        "open_job",
        "mark_not_interested",
        "prepare_application",
        "auto_fill_application",
        "rate_resume",
        "tailor_resume",
      ].includes(action)
    ) {
      return (
        typeof value.target_query === "string" && value.target_query.trim().length > 0
      );
    }
    return true;
  }
  return false;
}

function isCommandLink(value: unknown): value is { label: string; href: string } {
  return (
    isRecord(value) &&
    typeof value.label === "string" &&
    typeof value.href === "string" &&
    /^\/(?:resumes|applications\/[A-Za-z0-9_-]+\/(?:review|browser))$/.test(value.href)
  );
}

export function compactTitle(value: string): string {
  const compact = value.trim().replace(/\s+/g, " ");
  return compact.length > 42 ? `${compact.slice(0, 39)}…` : compact || "New conversation";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function createId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now()}-${Math.random().toString(16).slice(2)}`
  );
}
