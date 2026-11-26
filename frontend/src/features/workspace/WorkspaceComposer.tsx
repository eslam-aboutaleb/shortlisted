import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Mic, Send } from "@/components/ui/icons";

interface WorkspaceComposerProps {
  onSendMessage: (content: string) => Promise<boolean>;
  placeholder?: string;
  disabled?: boolean;
  draftKey?: string;
}

export function WorkspaceComposer({
  onSendMessage,
  placeholder = "Message the assistant...",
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
