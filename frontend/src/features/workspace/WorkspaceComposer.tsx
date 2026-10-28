import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Mic, Pause, Play, Send, Square, X } from "@/components/ui/icons";

interface WorkspaceComposerProps {
  onSendMessage: (content: string) => Promise<boolean>;
  onStopAudio?: () => void;
  onPauseCampaign?: () => void;
  onResumeCampaign?: () => void;
  onCancelCampaign?: () => void;
  isRunning?: boolean;
  isPaused?: boolean;
  isPlayingAudio?: boolean;
  activeResumeName?: string | null;
  placeholder?: string;
  disabled?: boolean;
  draftKey?: string;
}

export function WorkspaceComposer({
  onSendMessage,
  onStopAudio,
  onPauseCampaign,
  onResumeCampaign,
  onCancelCampaign,
  isRunning = false,
  isPaused = false,
  isPlayingAudio = false,
  activeResumeName,
  placeholder = "Message the assistant or steer your campaign...",
  disabled = false,
  draftKey,
}: WorkspaceComposerProps) {
  const [draft, setDraft] = useState(() => {
    try {
      return draftKey ? (localStorage.getItem(draftKey) ?? "") : "";
    } catch {
      return "";
    }
  });
  const [isSubmitting, setIsSubmitting] = useState(false);
  const composing = useRef(false);
  const sending = useRef(false);
  const textarea = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (draftKey) {
      try {
        localStorage.setItem(draftKey, draft);
      } catch {
        /* Draft caching is optional. */
      }
    }
  }, [draft, draftKey]);
  const handleSend = async () => {
    const text = draft.trim();
    if (!text || sending.current || disabled) return;
    sending.current = true;
    setIsSubmitting(true);
    try {
      if (await onSendMessage(text)) setDraft((value) => (value === draft ? "" : value));
    } finally {
      sending.current = false;
      setIsSubmitting(false);
      textarea.current?.focus();
    }
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (composing.current || event.nativeEvent.isComposing) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void handleSend();
    }
  };
  return (
    <div className="border-t border-border-subtle bg-raised p-3 sm:p-4">
      {isRunning ? (
        <div
          role="region"
          aria-label="Campaign run steering"
          className="mb-3 flex flex-wrap items-center gap-2 text-xs"
        >
          <span role="status">{isPaused ? "Campaign Paused" : "Campaign Running"}</span>
          {isPaused && onResumeCampaign ? (
            <button type="button" onClick={onResumeCampaign}>
              <Play className="size-4" /> Resume run
            </button>
          ) : null}
          {!isPaused && onPauseCampaign ? (
            <button type="button" onClick={onPauseCampaign}>
              <Pause className="size-4" /> Pause run
            </button>
          ) : null}
          {onCancelCampaign ? (
            <button type="button" onClick={onCancelCampaign}>
              <X className="size-4" /> Cancel run
            </button>
          ) : null}
        </div>
      ) : null}
      <button
        type="button"
        disabled={!draft || isSubmitting}
        onClick={() => {
          setDraft("");
          if (draftKey) {
            try {
              localStorage.removeItem(draftKey);
            } catch {
              /* Optional draft storage. */
            }
          }
        }}
        className="mb-2 text-xs text-secondary"
      >
        Clear drafts on this device
      </button>
      {isPlayingAudio && onStopAudio ? (
        <button type="button" onClick={onStopAudio}>
          <Square className="size-4" /> Stop audio
        </button>
      ) : null}
      {activeResumeName ? (
        <p className="mb-2 text-xs">
          Selected CV: <span>{activeResumeName}</span>
        </p>
      ) : null}
      <div className="flex items-end gap-2">
        <textarea
          ref={textarea}
          aria-label="Message the assistant"
          rows={2}
          value={draft}
          disabled={disabled}
          placeholder={placeholder}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
          onCompositionStart={() => {
            composing.current = true;
          }}
          onCompositionEnd={() => {
            composing.current = false;
          }}
          className="min-h-12 max-h-36 flex-1 resize-y rounded-xl border border-border bg-canvas px-3 py-2 text-sm"
        />
        <button
          type="button"
          disabled
          title="Voice input is not configured"
          aria-label="Voice input unavailable"
          className="p-2 text-secondary"
        >
          <Mic className="size-4" />
        </button>
        <button
          type="button"
          onClick={() => void handleSend()}
          disabled={!draft.trim() || isSubmitting || disabled}
          aria-label="Send message"
          className="rounded-xl bg-accent p-3 text-white disabled:opacity-50"
        >
          <Send className="size-4" />
        </button>
      </div>
      <p className="mt-1 text-xs text-secondary">
        Enter to send · Shift+Enter for newline
      </p>
    </div>
  );
}
