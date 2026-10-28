import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { PageHeader } from "@/components/layout/AppShell";
import { api, type AssistantMessage } from "@/lib/api";
import { assistantConversationStorageKey } from "@/features/assistant/conversations";
import { ActivityGroup } from "./ActivityGroup";
import { CapabilitiesDialog } from "./CapabilitiesDialog";
import { WorkspaceComposer } from "./WorkspaceComposer";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { WorkspaceDrawer } from "./WorkspaceDrawer";
import { receiptActivity } from "./receipts";
import { SearchResults } from "./SearchResults";
import { SearchCampaigns } from "./SearchCampaigns";
import { registerAppWebMcpTools } from "@/lib/webmcp";
import type { DrawerTarget } from "./types";

export function WorkspacePage() {
  const client = useQueryClient();
  const [threadId, setThreadId] = useState<string | null>(null);
  const [capabilitiesOpen, setCapabilitiesOpen] = useState(false);
  const [drawer, setDrawer] = useState<DrawerTarget>(null);
  const [error, setError] = useState<string | null>(null);
  const [deleteScope, setDeleteScope] = useState<"active" | "all" | null>(null);
  const [sending, setSending] = useState(false);
  const [creatingThread, setCreatingThread] = useState(false);
  const [localMessages, setLocalMessages] = useState<AssistantMessage[]>([]);
  const generation = useRef(0);
  const scope = assistantConversationStorageKey();
  const selectionKey = `${scope}:selected-thread`;
  useEffect(() => registerAppWebMcpTools(), [scope]);
  const threads = useQuery({
    queryKey: ["assistant-threads"],
    queryFn: api.listAssistantThreads,
    refetchInterval: 10000,
  });
  const history = useQuery({
    queryKey: ["assistant-messages", threadId],
    queryFn: () => api.listAssistantMessages(threadId!),
    enabled: Boolean(threadId),
    refetchInterval: sending ? false : 5000,
  });
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.getSettings });
  const connections = useQuery({
    queryKey: ["connections"],
    queryFn: api.listConnections,
    refetchInterval: 30000,
  });
  useEffect(() => {
    if (threadId || sending || creatingThread || !threads.data?.length) return;
    let selected: string | null = null;
    try {
      selected = sessionStorage.getItem(selectionKey);
    } catch {
      /* Optional selection cache. */
    }
    setThreadId(
      threads.data.find((item) => item.id === selected)?.id ?? threads.data[0]!.id,
    );
  }, [threads.data, threadId, selectionKey, sending, creatingThread]);
  const selectThread = (id: string) => {
    generation.current += 1;
    setLocalMessages([]);
    setError(null);
    setThreadId(id);
    try {
      sessionStorage.setItem(selectionKey, id);
    } catch {
      /* Optional selection cache. */
    }
  };
  const deleteConversations = async () => {
    try {
      if (deleteScope === "all") {
        const result = await api.deleteAssistantHistory();
        if (result.failed_ids.length)
          throw new Error(
            "Some conversations could not be deleted. Refresh history before retrying.",
          );
      } else if (threadId) await api.deleteAssistantThread(threadId);
      generation.current += 1;
      setLocalMessages([]);
      setError(null);
      try {
        sessionStorage.removeItem(selectionKey);
      } catch {
        /* Optional cache. */
      }
      await client.invalidateQueries({ queryKey: ["assistant-threads"] });
      const refreshed = await threads.refetch();
      setThreadId(refreshed.data?.[0]?.id ?? null);
      client.removeQueries({ queryKey: ["assistant-messages"] });
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Conversation deletion failed. Saved history is retained.",
      );
    }
  };
  const newThread = async () => {
    setCreatingThread(true);
    try {
      const created = await api.createAssistantThread({ title: "New Chat" });
      selectThread(created.id);
      await client.invalidateQueries({ queryKey: ["assistant-threads"] });
    } catch {
      setError("The conversation could not be created. Try again.");
    } finally {
      setCreatingThread(false);
    }
  };
  const send = async (content: string): Promise<boolean> => {
    if (sending) return false;
    setSending(true);
    setError(null);
    let target = threadId;
    const currentGeneration = generation.current;
    const optimisticId = `pending-${crypto.randomUUID()}`;
    try {
      if (!target) {
        const created = await api.createAssistantThread({ title: content.slice(0, 30) });
        target = created.id;
        await client.invalidateQueries({ queryKey: ["assistant-threads"] });
      }
      const selected = target;
      const userMessage: AssistantMessage = {
        id: optimisticId,
        thread_id: selected,
        role: "user",
        content,
        provenance: "USER_AUTHORITATIVE",
        attachments: [],
        tool_calls: [],
        created_at: new Date().toISOString(),
        metadata: {},
      };
      setLocalMessages((items) => [...items, userMessage]);
      const reply = await api.postAssistantMessage(selected, {
        content,
        role: "user",
        provenance: "USER_AUTHORITATIVE",
      });
      if (generation.current === currentGeneration)
        setLocalMessages((items) => [
          ...items.map((item) =>
            item.id === optimisticId &&
            typeof reply.metadata?.user_message_id === "string"
              ? { ...item, id: reply.metadata.user_message_id }
              : item,
          ),
          reply,
        ]);
      if (!threadId && generation.current === currentGeneration) {
        setThreadId(selected);
        try {
          sessionStorage.setItem(selectionKey, selected);
        } catch {
          /* Optional cache. */
        }
      }
      await client.invalidateQueries({ queryKey: ["search-campaigns"] });
      await client.invalidateQueries({ queryKey: ["assistant-messages", selected] });
      await client.invalidateQueries({ queryKey: ["assistant-threads"] });
      return true;
    } catch {
      if (generation.current === currentGeneration) {
        if (!threadId && target) {
          try {
            localStorage.setItem(`${scope}:draft:${target}`, content);
          } catch {
            /* Optional cache. */
          }
          setThreadId(target);
        }
        setLocalMessages((items) => items.filter((item) => item.id !== optimisticId));
        setError(
          "The reply could not be received. Check saved history and activity before retrying; work may have been accepted.",
        );
      }
      await client.invalidateQueries({ queryKey: ["assistant-messages", target] });
      return false;
    } finally {
      setSending(false);
    }
  };
  // History may arrive after a send. Merge by server IDs and reconcile optimistic
  // user messages only when the matching persisted turn and reply are present.
  const saved = history.data ?? [];
  const messages = [
    ...saved,
    ...localMessages.filter((item) => !saved.some((record) => record.id === item.id)),
  ];
  const activities = messages.flatMap(
    (message) => message.tool_calls?.map(receiptActivity) ?? [],
  );
  const active = threads.data?.find((item) => item.id === threadId);
  return (
    <div className="space-y-4">
      <PageHeader
        title="Agent Workspace"
        description="Search, inspect evidence, and prepare applications in one conversation."
        actions={
          <button
            type="button"
            onClick={() => setCapabilitiesOpen(true)}
            className="rounded-lg border border-border p-2 text-sm"
          >
            Capabilities
          </button>
        }
      />
      <ConfirmDialog
        open={Boolean(deleteScope)}
        onOpenChange={(open) => {
          if (!open) setDeleteScope(null);
        }}
        title={
          deleteScope === "all"
            ? "Delete all conversations?"
            : "Delete this conversation?"
        }
        description={
          deleteScope === "all"
            ? "Deletes all saved conversations from your account, including other devices and conversations not shown. This cannot be undone."
            : "Deletes this saved conversation from your account on all devices. This cannot be undone."
        }
        confirmLabel="Delete permanently"
        variant="destructive"
        onConfirm={() => void deleteConversations()}
      />
      <div className="grid gap-4 lg:grid-cols-[15rem_minmax(0,1fr)]">
        <aside
          aria-label="Conversation history"
          className="rounded-xl border border-border p-3"
        >
          <button
            type="button"
            onClick={() => void newThread()}
            disabled={sending || creatingThread}
            className="mb-3 rounded-lg bg-accent p-2 text-white"
          >
            New conversation
          </button>
          <div className="mb-3 flex flex-wrap gap-2 text-xs">
            <button
              type="button"
              disabled={!threadId || sending}
              onClick={() => setDeleteScope("active")}
            >
              Delete conversation
            </button>
            <button
              type="button"
              disabled={!threads.data?.length || sending}
              onClick={() => setDeleteScope("all")}
            >
              Delete all conversations
            </button>
          </div>
          <p className="mb-2 text-xs text-secondary">
            Showing the 50 most recent saved conversations.
          </p>
          {threads.isError ? (
            <p role="alert">
              History unavailable.{" "}
              <button onClick={() => void threads.refetch()}>Retry</button>
            </p>
          ) : null}
          <ul className="max-h-48 space-y-2 overflow-auto lg:max-h-[60vh]">
            {threads.data?.map((thread) => (
              <li key={thread.id}>
                <button
                  type="button"
                  aria-current={thread.id === threadId ? "true" : undefined}
                  onClick={() => selectThread(thread.id)}
                  className="w-full rounded-lg p-2 text-left text-sm"
                >
                  {thread.title}
                </button>
              </li>
            ))}
          </ul>
          <Link to="/connections" className="mt-3 block text-sm text-accent">
            Connections
          </Link>
          <p className="mt-1 text-xs text-secondary">
            {connections.isError
              ? "Connection status unavailable"
              : `${connections.data?.filter((item) => item.enabled && item.status === "connected" && item.last_tested_at).length ?? 0} providers passed diagnostics`}
          </p>
        </aside>
        <section
          aria-label="Agent workspace conversation"
          className="min-w-0 rounded-xl border border-border bg-raised"
        >
          <div
            className="border-b border-border p-4 text-sm"
            aria-label="Saved search preferences"
          >
            <h2 className="font-semibold">{active?.title ?? "New conversation"}</h2>
            {settings.data ? (
              <>
                <p>Roles: {settings.data.included_roles.join(", ") || "Not set"}</p>
                <p>Locations: {settings.data.locations.join(", ") || "Not set"}</p>
                <p>
                  Excluded employers:{" "}
                  {settings.data.excluded_companies.names.join(", ") || "None saved"}
                </p>
                <p className="text-secondary">
                  Preferences version {settings.data.version} · Applications require
                  review
                </p>
              </>
            ) : (
              <p>Search preferences {settings.isError ? "unavailable" : "loading…"}</p>
            )}
          </div>
          <SearchCampaigns
            busy={sending || creatingThread}
            onSearch={(campaign) => {
              void send(
                `Search saved campaign ${campaign.id} using its saved query: ${campaign.query}. Do not submit applications.`,
              );
            }}
          />
          <div className="max-h-[60vh] space-y-4 overflow-y-auto p-4">
            {history.isPending && threadId ? (
              <p role="status">Loading conversation…</p>
            ) : null}
            {history.isError ? (
              <p role="alert">
                Messages could not be loaded.{" "}
                <button onClick={() => void history.refetch()}>Retry</button>
              </p>
            ) : null}
            {!messages.length && !history.isError ? (
              <p>
                Describe your target roles, ask about your verified profile, or inspect an
                application.
              </p>
            ) : null}
            {messages.map((message) => (
              <article
                key={message.id}
                aria-label={`${message.role} message`}
                className="rounded-xl bg-surface-sunken p-3 text-sm"
              >
                <p className="whitespace-pre-wrap">{message.content}</p>
                {message.tool_calls
                  ?.filter((receipt) => receipt.tool_name === "search_jobs")
                  .map((receipt) => (
                    <SearchResults
                      key={receipt.call_id}
                      receipt={receipt}
                      onInspect={(jobId) => setDrawer({ type: "job", jobId })}
                      onPrepare={(jobId) => {
                        void send(
                          `Prepare saved job ${jobId} for review. Do not submit it.`,
                        );
                      }}
                    />
                  ))}
                {message.tool_calls?.length ? (
                  <details className="mt-2">
                    <summary>Execution receipts ({message.tool_calls.length})</summary>
                    {message.tool_calls.map((receipt) => (
                      <div key={receipt.call_id} className="mt-2">
                        <p>
                          {receipt.tool_name} ·{" "}
                          {receipt.status ?? (receipt.error ? "FAILED" : "Recorded")}
                        </p>
                        <pre className="overflow-auto whitespace-pre-wrap text-xs">
                          {JSON.stringify(receipt.output_result, null, 2)}
                        </pre>
                      </div>
                    ))}
                  </details>
                ) : null}
              </article>
            ))}
            {activities.length ? (
              <ActivityGroup
                items={activities}
                onOpenJob={(jobId) => setDrawer({ type: "job", jobId })}
                onOpenApplication={(applicationId) =>
                  setDrawer({ type: "application", applicationId })
                }
              />
            ) : null}
            {sending ? <p role="status">Processing your request…</p> : null}
            {error ? <p role="alert">{error}</p> : null}
          </div>
          <WorkspaceComposer
            key={`${scope}:${threadId ?? "new"}`}
            draftKey={`${scope}:draft:${threadId ?? "new"}`}
            onSendMessage={send}
            disabled={sending || creatingThread}
          />
        </section>
      </div>
      <CapabilitiesDialog
        open={capabilitiesOpen}
        onClose={() => setCapabilitiesOpen(false)}
      />
      <WorkspaceDrawer target={drawer} onClose={() => setDrawer(null)} />
    </div>
  );
}
