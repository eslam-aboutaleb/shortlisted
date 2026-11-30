/** Conversational job search with persisted server messages and execution receipts. */

import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { PageHeader } from "@/components/layout/AppShell";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { useSaveSettings, useSettings } from "@/features/settings/queries";
import { api, type SettingsPayload, type SettingsResponse } from "@/lib/api";
import type { AppRoutePath } from "@/router";
import { AssistantCommandCard } from "./AssistantCommandCard";
import {
  assistantConversationStorageKey,
  compactTitle,
  createAssistantConversation,
  readAssistantConversations,
  writeAssistantConversations,
  type AssistantChatMessage,
  type AssistantPage,
  type PreferenceProposal,
  type PreferenceUpdates,
} from "./conversations";

const REMOTE_SCOPES = ["global", "country", "region", "site_only", "unknown"] as const;
const SENIORITY_LEVELS = [
  "INTERN",
  "ENTRY",
  "JUNIOR",
  "MID",
  "SENIOR",
  "STAFF",
  "PRINCIPAL",
  "LEAD",
  "DIRECTOR",
  "EXECUTIVE",
  "UNKNOWN",
] as const;
const STARTER_PROMPTS = [
  "Find remote mid-level roles that fit my CV",
  "Help me focus my search on the skills in my CV",
  "Look for jobs in Cairo and nearby remote roles",
];
const PAGE_PATHS = {
  dashboard: "/",
  jobs: "/jobs",
  applications: "/applications",
  analytics: "/analytics",
  profile: "/profile",
  resumes: "/resumes",
  "answer-bank": "/answer-bank",
  settings: "/settings",
} satisfies Record<AssistantPage, AppRoutePath>;

function createId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now()}-${Math.random().toString(16).slice(2)}`
  );
}

function lines(values: readonly string[] | undefined): string {
  return (values ?? []).join("\n");
}

function parseLines(value: string): string[] {
  return [
    ...new Set(
      value
        .split("\n")
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ];
}

export function SearchCopilotPage() {
  const [initialHistory] = useState(() => {
    const key = assistantConversationStorageKey();
    const stored = readAssistantConversations(key);
    return {
      key,
      conversations: stored.length > 0 ? stored : [createAssistantConversation()],
    };
  });
  const [conversations, setConversations] = useState(initialHistory.conversations);
  const [activeConversationId, setActiveConversationId] = useState(
    () => initialHistory.conversations[0]!.id,
  );
  const [historySaved, setHistorySaved] = useState(true);
  const [clearHistoryOpen, setClearHistoryOpen] = useState(false);
  const [deleteConversationOpen, setDeleteConversationOpen] = useState(false);
  const activeConversation =
    conversations.find((conversation) => conversation.id === activeConversationId) ??
    conversations[0]!;
  const messages = activeConversation.messages;
  const settings = useSettings();
  const facts = useQuery({
    queryKey: ["career-facts"],
    queryFn: () => api.listCareerFacts(),
    staleTime: 30_000,
  });
  const saveSettings = useSaveSettings();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const endOfChat = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();

  useEffect(() => {
    setHistorySaved(writeAssistantConversations(initialHistory.key, conversations));
  }, [initialHistory.key, conversations]);

  useEffect(() => {
    endOfChat.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  const serverThreads = useRef(new Set<string>());
  useEffect(() => {
    let mounted = true;
    void (async () => {
      try {
        const threads = await api.listAssistantThreads();
        const restored = await Promise.all(
          threads.slice(0, 15).map(async (thread) => {
            const history = await api.listAssistantMessages(thread.id);
            serverThreads.current.add(thread.id);
            return {
              id: thread.id,
              threadId: thread.id,
              title: thread.title,
              updatedAt: new Date(thread.updated_at).getTime(),
              messages: history
                .filter((m) => m.role === "user" || m.role === "assistant")
                .map((m): AssistantChatMessage => ({
                  id: m.id,
                  role: m.role as "user" | "assistant",
                  content: m.content,
                  toolCalls: m.tool_calls ?? [],
                })),
            };
          }),
        );
        if (mounted && restored.length) {
          setConversations(restored);
          setActiveConversationId(restored[0]!.id);
        }
      } catch (error) {
        if (mounted)
          setNotice(
            error instanceof Error
              ? error.message
              : "Server history could not be restored.",
          );
      }
    })();
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => () => controller.current?.abort(), []);

  const updateMessages = (
    conversationId: string,
    update: (current: AssistantChatMessage[]) => AssistantChatMessage[],
  ) => {
    setConversations((current) =>
      current
        .map((conversation) => {
          if (conversation.id !== conversationId) return conversation;
          const nextMessages = update(conversation.messages).slice(-80);
          const firstPrompt = nextMessages.find(
            (message) => message.role === "user",
          )?.content;
          return {
            ...conversation,
            messages: nextMessages,
            title: firstPrompt ? compactTitle(firstPrompt) : "New conversation",
            updatedAt: Date.now(),
          };
        })
        .sort((a, b) => b.updatedAt - a.updatedAt)
        .slice(0, 15),
    );
  };

  const startNewConversation = () => {
    if (busy) return;
    if (activeConversation.messages.length === 0) return;
    const conversation = createAssistantConversation();
    setConversations((current) => [conversation, ...current].slice(0, 15));
    setActiveConversationId(conversation.id);
    setDraft("");
    setNotice(null);
  };

  const clearHistory = async () => {
    try {
      const result = await api.deleteAssistantHistory();
      if (result.failed_ids.length)
        throw new Error(
          "Some conversations could not be deleted. Refresh history and retry.",
        );
      serverThreads.current.clear();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "History could not be deleted.");
      return;
    }
    const conversation = createAssistantConversation();
    setConversations([conversation]);
    setActiveConversationId(conversation.id);
    setDraft("");
    setNotice(null);
  };

  const deleteActiveConversation = async () => {
    try {
      await api.deleteAssistantThread(activeConversation.threadId);
      serverThreads.current.delete(activeConversation.threadId);
      const remaining = conversations.filter(
        (conversation) => conversation.id !== activeConversation.id,
      );
      const next = remaining.length ? remaining : [createAssistantConversation()];
      setConversations(next);
      setActiveConversationId(next[0]!.id);
      setDraft("");
      setNotice(null);
    } catch (error) {
      setNotice(
        error instanceof Error
          ? error.message
          : "The conversation could not be deleted. Saved history is retained.",
      );
    }
  };

  const submit = async (value: string) => {
    const content = value.trim();
    if (!content || busy) return;
    const conversationId = activeConversation.id;
    const threadId = activeConversation.threadId;
    setDraft("");
    setNotice(null);
    const userMessage: AssistantChatMessage = { id: createId(), role: "user", content };
    const assistantMessage: AssistantChatMessage = {
      id: createId(),
      role: "assistant",
      content: "",
    };
    const history = [...messages, userMessage];
    updateMessages(conversationId, () => [...history, assistantMessage]);
    setBusy(true);
    const abort = new AbortController();
    controller.current = abort;
    try {
      let persistedThreadId = threadId;
      if (!serverThreads.current.has(threadId)) {
        const created = await api.createAssistantThread({ title: compactTitle(content) });
        persistedThreadId = created.id;
        serverThreads.current.add(created.id);
        setConversations((current) =>
          current.map((c) =>
            c.id === conversationId ? { ...c, threadId: created.id } : c,
          ),
        );
      }
      const reply = await api.postAssistantMessage(persistedThreadId, {
        content,
        role: "user",
        provenance: "USER_AUTHORITATIVE",
      });
      updateMessages(conversationId, (current) =>
        current.map((m) =>
          m.id === assistantMessage.id
            ? {
                ...m,
                id: reply.id,
                content: reply.content,
                toolCalls: reply.tool_calls ?? [],
              }
            : m,
        ),
      );
    } catch (error) {
      const wasStopped = error instanceof DOMException && error.name === "AbortError";
      if (wasStopped) {
        updateMessages(conversationId, (current) =>
          current.map((message) =>
            message.id === assistantMessage.id
              ? {
                  ...message,
                  content:
                    "Stopped waiting. Check server history before retrying; an accepted request may still finish.",
                }
              : message,
          ),
        );
      } else {
        updateMessages(conversationId, (current) =>
          current.map((message) =>
            message.id === assistantMessage.id
              ? {
                  ...message,
                  content:
                    error instanceof Error
                      ? error.message
                      : "The assistant could not connect. Check that the API is running and try again.",
                  error: true,
                }
              : message,
          ),
        );
      }
    } finally {
      controller.current = null;
      setBusy(false);
    }
  };

  const saveProposal = async (payload: SettingsPayload) => {
    const result = await saveSettings.mutateAsync(payload);
    setNotice("Search preferences saved. Start discovery when you’re ready.");
    return result;
  };

  const startSearch = async (): Promise<boolean> => {
    setNotice(null);
    try {
      const run = await api.startSearch({ idempotency_key: `assistant:${createId()}` });
      setNotice(
        run.replayed
          ? "This discovery run is already in progress. Its results will appear on Jobs."
          : "Search started. New matches will appear on Jobs as sources return results.",
      );
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
        queryClient.invalidateQueries({ queryKey: ["discovery-runs"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] }),
        queryClient.invalidateQueries({ queryKey: ["settings"] }),
      ]);
      return true;
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not start this search.");
      return false;
    }
  };

  const ready = settings.isSuccess && facts.isSuccess;

  const completeCommand = (
    conversationId: string,
    messageId: string,
    result: string,
    link?: { label: string; href: string },
  ) => {
    updateMessages(conversationId, (current) =>
      current.map((message) =>
        message.id === messageId
          ? {
              ...message,
              commandResult: result,
              ...(link ? { commandLink: link } : {}),
            }
          : message,
      ),
    );
  };

  const openPage = (page: AssistantPage) => {
    void navigate({ to: PAGE_PATHS[page] });
  };
  const openJob = (jobId: string) => {
    void navigate({ to: `/jobs/${jobId}` as never });
  };

  return (
    <>
      <PageHeader
        title="Search assistant"
        description="Shape a better search in conversation. Suggestions are grounded in verified CV facts, and you approve each change."
      />
      <ReadinessNotice />

      <section
        className="mb-5 grid gap-3 sm:grid-cols-3"
        aria-label="How the assistant works"
      >
        <FeatureCard
          title="Search from your CV"
          text="Only verified facts approved for application use are shared with the assistant."
        />
        <FeatureCard
          title="Edit before saving"
          text="Preference suggestions arrive as interactive cards you can change."
        />
        <FeatureCard
          title="Review every application"
          text="Form answers must map to CV evidence. You review and submit applications yourself."
        />
      </section>

      <section
        aria-label="Conversation history"
        className="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-border-subtle bg-raised p-3"
      >
        <div className="mr-1 min-w-0 flex-1">
          <p className="text-xs font-semibold">Recent conversations</p>
          <p className="mt-0.5 text-[11px] text-secondary">
            {historySaved
              ? "History is saved in this browser on this device."
              : "Browser storage is unavailable; this history may not survive a refresh."}
          </p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy || activeConversation.messages.length === 0}
          onClick={startNewConversation}
        >
          New chat
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={
            busy ||
            conversations.every((conversation) => conversation.messages.length === 0)
          }
          onClick={() => setClearHistoryOpen(true)}
        >
          Delete all conversations
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={busy || !serverThreads.current.has(activeConversation.threadId)}
          onClick={() => setDeleteConversationOpen(true)}
        >
          Delete conversation
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={busy || !draft}
          onClick={() => {
            setDraft("");
            setNotice("Draft cleared on this device. Saved conversations are unchanged.");
          }}
        >
          Clear drafts on this device
        </Button>
        <p className="w-full text-xs text-secondary">
          Showing up to 15 recent conversations. Other saved conversations remain in your
          account.
        </p>
        <div className="flex w-full gap-2 overflow-x-auto pt-1" role="list">
          {conversations.map((conversation) => (
            <button
              key={conversation.id}
              type="button"
              role="listitem"
              aria-pressed={conversation.id === activeConversation.id}
              disabled={busy}
              onClick={() => {
                setActiveConversationId(conversation.id);
                setDraft("");
                setNotice(null);
              }}
              className={[
                "max-w-56 shrink-0 truncate rounded-full border px-3 py-1.5 text-xs transition",
                conversation.id === activeConversation.id
                  ? "border-accent bg-accent-subtle font-semibold text-primary"
                  : "border-border text-secondary hover:bg-surface-sunken",
              ].join(" ")}
              title={conversation.title}
            >
              {conversation.title}
            </button>
          ))}
        </div>
      </section>

      <div className="flex max-h-[80vh] flex-col overflow-hidden rounded-2xl border border-border-subtle bg-raised shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-subtle px-5 py-4">
          <div>
            <h2 className="font-semibold">Your search conversation</h2>
            <p className="mt-1 text-xs text-secondary">
              AG-UI assistant · recent turns are included as chat memory
            </p>
          </div>
          <span className="inline-flex items-center gap-2 rounded-full bg-accent-subtle px-3 py-1 text-xs font-medium text-primary">
            <span aria-hidden="true" className="size-2 rounded-full bg-status-success" />
            CV evidence protected
          </span>
        </div>

        {settings.isPending || facts.isPending ? (
          <LoadingState label="Loading your search and CV facts" />
        ) : null}
        {settings.error ? <ErrorState error={settings.error} /> : null}
        {facts.error ? <ErrorState error={facts.error} /> : null}

        {ready ? (
          <>
            {(facts.data?.length ?? 0) === 0 ? (
              <div className="mx-5 mt-5">
                <EmptyState
                  title="Add your CV to personalize search"
                  description="You can still refine job preferences here. Upload a CV on Profile to ground recommendations and application answers in your experience."
                  action={
                    <Link
                      to="/profile"
                      className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-sunken"
                    >
                      Open profile
                    </Link>
                  }
                />
              </div>
            ) : null}

            <div
              // min-h-0 is required: a flex child defaults to min-height: auto and
              // will not shrink below its content, so without it the messages region
              // refuses to shrink and the card overflows its max-h-[80vh] ceiling.
              className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-5 sm:px-6"
              aria-live="polite"
              aria-label="Assistant messages"
            >
              {messages.length === 0 ? (
                <div className="mx-auto max-w-2xl py-4 text-center">
                  <p className="text-lg font-semibold">
                    What kind of role are you looking for?
                  </p>
                  <p className="mt-2 text-sm text-secondary">
                    Mention location, seniority, remote preference, or skills. I’ll show
                    proposed filters before saving them.
                  </p>
                  <div className="mt-5 flex flex-wrap justify-center gap-2">
                    {STARTER_PROMPTS.map((prompt) => (
                      <button
                        key={prompt}
                        type="button"
                        onClick={() => void submit(prompt)}
                        className="rounded-full border border-border px-3 py-2 text-left text-xs text-secondary transition hover:border-accent hover:bg-accent-subtle hover:text-primary"
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                messages.map((message) => (
                  <div
                    key={message.id}
                    className={
                      message.role === "user"
                        ? "ml-auto max-w-[90%] sm:max-w-[75%]"
                        : "mr-auto max-w-full sm:max-w-[88%]"
                    }
                  >
                    <div
                      className={[
                        "whitespace-pre-wrap rounded-2xl px-4 py-3 text-sm leading-6",
                        message.role === "user"
                          ? "rounded-br-sm bg-accent text-white"
                          : message.error
                            ? "rounded-bl-sm border border-status-danger bg-status-danger-surface text-primary"
                            : "rounded-bl-sm bg-surface-sunken text-primary",
                      ].join(" ")}
                    >
                      {message.content ||
                        (busy && message.role === "assistant"
                          ? "Thinking through your search…"
                          : "")}
                    </div>
                    {message.toolCalls?.length ? (
                      <details className="mt-2 rounded-lg border p-3 text-sm">
                        <summary className="cursor-pointer">
                          Execution receipts ({message.toolCalls.length})
                        </summary>
                        {message.toolCalls.map((call) => (
                          <div key={call.call_id} className="mt-2">
                            <p>
                              {call.tool_name}
                              {call.error ? ` — failed: ${call.error}` : ""}
                            </p>
                            <pre className="overflow-auto whitespace-pre-wrap text-xs">
                              {JSON.stringify(call.output_result, null, 2)}
                            </pre>
                          </div>
                        ))}
                      </details>
                    ) : null}
                    {message.proposal ? (
                      <PreferenceProposalCard
                        key={message.id}
                        proposal={message.proposal}
                        settings={settings.data}
                        saving={saveSettings.isPending}
                        onSave={saveProposal}
                        onStartSearch={startSearch}
                      />
                    ) : null}
                    {message.command ? (
                      <AssistantCommandCard
                        command={message.command}
                        result={message.commandResult}
                        resultLink={message.commandLink}
                        searchSettings={settings.data}
                        onNavigate={openPage}
                        onOpenJob={openJob}
                        onComplete={(result, link) =>
                          completeCommand(activeConversation.id, message.id, result, link)
                        }
                      />
                    ) : null}
                  </div>
                ))
              )}
              <div ref={endOfChat} />
            </div>

            {notice ? (
              <p
                role="status"
                className="mx-4 mb-3 rounded-lg border border-status-action bg-status-action-surface px-4 py-3 text-sm sm:mx-6"
              >
                {notice}
              </p>
            ) : null}
            {saveSettings.error ? (
              <p
                role="alert"
                className="mx-4 mb-3 rounded-lg border border-status-danger bg-status-danger-surface px-4 py-3 text-sm sm:mx-6"
              >
                {saveSettings.error.message}
              </p>
            ) : null}

            <form
              className="border-t border-border-subtle bg-surface-sunken/50 p-4 sm:p-5"
              onSubmit={(event) => {
                event.preventDefault();
                void submit(draft);
              }}
            >
              <label htmlFor="search-assistant-input" className="sr-only">
                Message the search assistant
              </label>
              <div className="flex items-end gap-2">
                <textarea
                  id="search-assistant-input"
                  rows={2}
                  maxLength={2_000}
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  placeholder="Describe the jobs you want…"
                  className="max-h-40 min-h-12 flex-1 resize-y rounded-xl border border-border bg-raised px-4 py-3 text-sm outline-none transition focus:border-accent focus:ring-2 focus:ring-accent/20"
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey) {
                      event.preventDefault();
                      void submit(draft);
                    }
                  }}
                />
                {busy ? (
                  <button
                    type="button"
                    disabled
                    className="rounded-xl border border-border px-4 py-3 text-sm font-semibold hover:bg-raised"
                  >
                    Working…
                  </button>
                ) : (
                  <button
                    type="submit"
                    disabled={!draft.trim()}
                    className="rounded-xl bg-accent px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:brightness-95 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    Send
                  </button>
                )}
              </div>
              <p className="mt-2 px-1 text-xs text-secondary">
                Enter to send · Shift + Enter for a new line
              </p>
            </form>
          </>
        ) : null}
      </div>
      <ConfirmDialog
        open={clearHistoryOpen}
        onOpenChange={setClearHistoryOpen}
        title="Delete all conversations?"
        description="Deletes all saved conversations from your account, including other devices and conversations not currently shown. This cannot be undone. Your jobs, filters, and applications are unchanged."
        confirmLabel="Delete all conversations"
        variant="destructive"
        onConfirm={clearHistory}
      />
      <ConfirmDialog
        open={deleteConversationOpen}
        onOpenChange={setDeleteConversationOpen}
        title="Delete this conversation?"
        description="Deletes this saved conversation from your account on all devices. This cannot be undone."
        confirmLabel="Delete conversation"
        variant="destructive"
        onConfirm={() => void deleteActiveConversation()}
      />
    </>
  );
}

function FeatureCard({ title, text }: { title: string; text: string }) {
  return (
    <div className="rounded-xl border border-border-subtle bg-raised p-4">
      <h2 className="text-sm font-semibold">{title}</h2>
      <p className="mt-1 text-xs leading-5 text-secondary">{text}</p>
    </div>
  );
}

function PreferenceProposalCard({
  proposal,
  settings,
  saving,
  onSave,
  onStartSearch,
}: {
  proposal: PreferenceProposal;
  settings: SettingsResponse;
  saving: boolean;
  onSave: (payload: SettingsPayload) => Promise<SettingsResponse>;
  onStartSearch: () => Promise<boolean>;
}) {
  const [updates, setUpdates] = useState<PreferenceUpdates>(proposal.updates);
  const [saved, setSaved] = useState(false);
  const [searching, setSearching] = useState(false);
  const [started, setStarted] = useState(false);
  const writeList = (
    field:
      "included_roles" | "locations" | "technologies" | "industries" | "seniority_levels",
    value: string,
  ) => {
    setUpdates((current) => ({ ...current, [field]: parseLines(value) }));
    setSaved(false);
    setStarted(false);
  };
  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    const payload: SettingsPayload = {
      ...settings,
      included_roles: updates.included_roles ?? settings.included_roles,
      locations: updates.locations ?? settings.locations,
      remote_scope: updates.remote_scope ?? settings.remote_scope,
      seniority_levels: updates.seniority_levels ?? settings.seniority_levels,
      technologies: updates.technologies ?? settings.technologies,
      industries: updates.industries ?? settings.industries,
      version: settings.version,
    };
    try {
      await onSave(payload);
      setSaved(true);
      setStarted(false);
    } catch {
      setSaved(false);
    }
  };
  const startDiscovery = async () => {
    setSearching(true);
    try {
      setStarted(await onStartSearch());
    } finally {
      setSearching(false);
    }
  };

  return (
    <section
      className="mt-3 overflow-hidden rounded-2xl border border-accent/30 bg-raised shadow-sm"
      aria-label="Proposed search preferences"
    >
      <div className="flex items-start gap-3 bg-accent-subtle px-4 py-3">
        <span
          aria-hidden="true"
          className="mt-1 flex size-7 shrink-0 items-center justify-center rounded-lg bg-raised text-sm"
        >
          ✦
        </span>
        <div>
          <h3 className="text-sm font-semibold">Proposed search update</h3>
          <p className="mt-0.5 text-xs text-secondary">
            These values replace the saved filters for each field. Keep any entries you
            still want.
          </p>
        </div>
      </div>
      <form className="space-y-3 p-4" onSubmit={onSubmit}>
        <EditableList
          label="Target roles"
          field="included_roles"
          current={settings.included_roles}
          updates={updates}
          onChange={writeList}
        />
        <EditableList
          label="Locations"
          field="locations"
          current={settings.locations}
          updates={updates}
          onChange={writeList}
        />
        <EditableList
          label="Seniority"
          field="seniority_levels"
          current={settings.seniority_levels}
          updates={updates}
          onChange={writeList}
          options={SENIORITY_LEVELS}
        />
        <EditableList
          label="Skills and technologies"
          field="technologies"
          current={settings.technologies}
          updates={updates}
          onChange={writeList}
        />
        <EditableList
          label="Industries"
          field="industries"
          current={settings.industries}
          updates={updates}
          onChange={writeList}
        />
        <label className="block text-xs font-medium text-secondary">
          Remote scope
          <select
            value={updates.remote_scope ?? settings.remote_scope}
            onChange={(event) => {
              setUpdates((current) => ({ ...current, remote_scope: event.target.value }));
              setSaved(false);
              setStarted(false);
            }}
            className="mt-1 block w-full rounded-lg border border-border bg-raised px-3 py-2 text-sm text-primary"
          >
            {REMOTE_SCOPES.map((scope) => (
              <option key={scope} value={scope}>
                {scope.replaceAll("_", " ")}
              </option>
            ))}
          </select>
        </label>

        {proposal.reasoning ? (
          <p className="rounded-lg bg-surface-sunken px-3 py-2 text-xs leading-5 text-secondary">
            {proposal.reasoning}
          </p>
        ) : null}
        {proposal.evidence.length > 0 ? (
          <div className="rounded-lg border border-border-subtle px-3 py-2">
            <p className="text-xs font-semibold">CV evidence used</p>
            <ul className="mt-1 flex flex-wrap gap-1.5">
              {proposal.evidence.map((fact) => (
                <li
                  key={fact.id}
                  className="rounded-full bg-surface-sunken px-2 py-1 text-[11px] text-secondary"
                >
                  {fact.title} · {fact.category}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {proposal.clarifyingQuestions.length > 0 ? (
          <div className="text-xs text-secondary">
            <p className="font-semibold">A couple of details to consider</p>
            <ul className="mt-1 list-inside list-disc">
              {proposal.clarifyingQuestions.map((question) => (
                <li key={question}>{question}</li>
              ))}
            </ul>
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="submit"
            disabled={saving}
            className="rounded-lg bg-accent px-3 py-2 text-xs font-semibold text-white hover:brightness-95 disabled:opacity-50"
          >
            {saving ? "Saving…" : saved ? "Saved" : "Save preferences"}
          </button>
          {saved ? (
            <button
              type="button"
              disabled={searching || started}
              onClick={() => void startDiscovery()}
              className="rounded-lg border border-border px-3 py-2 text-xs font-semibold hover:bg-surface-sunken disabled:opacity-50"
            >
              {searching
                ? "Starting…"
                : started
                  ? "Discovery started"
                  : "Start discovery"}
            </button>
          ) : null}
          <span className="text-[11px] text-secondary">
            Application submission remains manual.
          </span>
        </div>
      </form>
    </section>
  );
}

function EditableList<
  T extends
    "included_roles" | "locations" | "technologies" | "industries" | "seniority_levels",
>({
  label,
  field,
  current,
  updates,
  onChange,
  options,
}: {
  label: string;
  field: T;
  current: string[];
  updates: PreferenceUpdates;
  onChange: (field: T, value: string) => void;
  options?: readonly string[];
}) {
  const value = updates[field] ?? current;
  return options ? (
    <fieldset className="block text-xs font-medium text-secondary">
      <legend>{label}</legend>
      <div className="mt-2 flex flex-wrap gap-2">
        {options
          .filter((option) => option !== "UNKNOWN")
          .map((option) => {
            const selected = value.includes(option);
            return (
              <button
                key={option}
                type="button"
                aria-pressed={selected}
                onClick={() =>
                  onChange(
                    field,
                    lines(
                      selected
                        ? value.filter((item) => item !== option)
                        : [...value, option],
                    ),
                  )
                }
                className={
                  selected
                    ? "rounded-full border border-accent bg-accent-subtle px-2.5 py-1 text-[11px] font-semibold text-primary"
                    : "rounded-full border border-border px-2.5 py-1 text-[11px] hover:bg-surface-sunken"
                }
              >
                {option.replaceAll("_", " ").toLowerCase()}
              </button>
            );
          })}
      </div>
    </fieldset>
  ) : (
    <LinesField label={label} value={value} onChange={(next) => onChange(field, next)} />
  );
}

/**
 * A one-entry-per-line editor. It keeps the raw text the user is typing:
 * the parsed list drops blank lines, so rendering the list back into the
 * box on every keystroke would swallow each newline as soon as it was typed
 * and make a second entry impossible to start.
 */
function LinesField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: readonly string[];
  onChange: (raw: string) => void;
}) {
  const [raw, setRaw] = useState(() => lines(value));
  return (
    <label className="block text-xs font-medium text-secondary">
      {label}
      <textarea
        rows={2}
        value={raw}
        onChange={(event) => {
          setRaw(event.target.value);
          onChange(event.target.value);
        }}
        placeholder="One per line"
        className="mt-1 block w-full rounded-lg border border-border bg-raised px-3 py-2 text-sm text-primary"
      />
    </label>
  );
}
