"use client";

/**
 * AI Copilot — a real conversation, backed by agent-orchestrator's chat router
 * (``CopilotChatService``): every message either answers directly (grounded in a hand-authored,
 * accurate description of what this platform actually has today — never the aspirational design
 * docs), invokes one real direct action (import transactions, run the anomaly scan, compute risk
 * scores, resolve vendors, generate a report, generate embeddings — confirmed against the real
 * result, never a fabricated "done"), or hands off to the existing, unmodified investigation
 * pipeline (planner → evidence specialists → evaluation → guardrail → human sign-off) for anything
 * that needs real evidence-gathering or could result in a drafted finding. Nothing here
 * reimplements that pipeline — a "run reference" message is a thin pointer at it, with the same
 * real HITL approve/edit/reject affordance the old task-form UI had, now inline in the thread.
 *
 * No token streaming: agent-orchestrator's LLM client is request/response, not SSE, so this shows
 * a real "Thinking…" indicator and reveals the full response on arrival — an honest non-streaming
 * UX, not a fake typing effect.
 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import ReactMarkdown from "react-markdown";
import { useRouter } from "next/navigation";
import { ArrowUp, Paperclip, ScanSearch, FileText, Network, ShieldAlert, Zap } from "lucide-react";

import { bffGet, bffPost, bffUpload } from "@/lib/client-api";
import type { CopilotMessage, DocumentSummary, HitlDecision } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Sparkle } from "@/components/Logo";
import { ErrorNotice, Skeleton } from "@/components/ui";

const STARTERS = [
  { icon: ScanSearch, text: "Run the anomaly scan" },
  { icon: ShieldAlert, text: "Which vendors carry the highest risk scores, and why?" },
  { icon: Network, text: "Resolve vendor identities in the knowledge graph" },
  { icon: FileText, text: "How do I generate a report?" },
] as const;

const DECISION_LABEL: Record<HitlDecision, string> = {
  approve: "approved",
  edit: "edited",
  reject: "rejected",
};

export function CopilotPanel({
  engagementId,
  initialPrompt,
}: {
  engagementId: string;
  /** A prompt handed over from the home page's prompt box (`?q=`), sent once on arrival. */
  initialPrompt?: string;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const toast = useToast();
  const messagesKey = ["copilot-messages", engagementId];
  const [draft, setDraft] = useState("");
  const scrollAnchorRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const initialPromptSentRef = useRef(false);

  const { data, isLoading, error } = useQuery({
    queryKey: messagesKey,
    queryFn: () =>
      bffGet<CopilotMessage[]>(`/api/bff/engagements/${engagementId}/copilot/messages`),
  });

  const sendMessage = useMutation({
    mutationFn: (content: string) =>
      bffPost<CopilotMessage[]>(`/api/bff/engagements/${engagementId}/copilot/messages`, {
        content,
      }),
    onSuccess: () => {
      setDraft("");
      void queryClient.invalidateQueries({ queryKey: messagesKey });
    },
  });

  // Document upload isn't an LLM tool call — an LLM can't attach binary bytes to a JSON tool
  // call — it's a real file upload through the same endpoint EvidencePanel's Documents page uses,
  // then a chat message naming the real resulting document so the assistant can act on it (e.g.
  // generate embeddings for it) with a real id, not a guessed one.
  const uploadDocument = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return bffUpload<DocumentSummary>(`/api/bff/engagements/${engagementId}/documents`, form);
    },
    onSuccess: (doc) => {
      if (fileInputRef.current) fileInputRef.current.value = "";
      toast.show(`Uploaded "${doc.original_filename}".`);
      sendMessage.mutate(
        `I uploaded a document: "${doc.original_filename}" (document_id: ${doc.id}).`,
      );
    },
  });

  useEffect(() => {
    scrollAnchorRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [data?.length, sendMessage.isPending, uploadDocument.isPending]);

  // Send the home-page prompt exactly once, then drop `?q=` from the URL so a reload or a
  // back-navigation can't re-send it as a duplicate message.
  useEffect(() => {
    if (!initialPrompt || initialPromptSentRef.current) return;
    initialPromptSentRef.current = true;
    sendMessage.mutate(initialPrompt);
    router.replace(`/engagements/${engagementId}/copilot`, { scroll: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialPrompt]);

  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 192)}px`;
  }, [draft]);

  function handleSend(text: string = draft) {
    const content = text.trim();
    if (!content || sendMessage.isPending) return;
    sendMessage.mutate(content);
  }

  const isEmpty = data !== undefined && data.length === 0 && !sendMessage.isPending;

  return (
    <div className="copilot-wrap">
      <div className="copilot-thread mt-4">
        {isLoading ? (
          <div className="grid gap-4">
            <Skeleton className="ml-auto h-12 w-1/2" />
            <Skeleton className="h-20 w-3/4" />
          </div>
        ) : null}
        {error ? <ErrorNotice error={error} /> : null}

        {isEmpty ? (
          <div className="copilot-empty">
            <h1 className="hero-greeting">
              <span className="ai-gradient-text">How can I help with this engagement?</span>
            </h1>
            <p className="lede mt-3 text-[15px]">
              Ask how something works, ask a question grounded in this engagement&apos;s evidence,
              or ask it to act — import transactions, run the anomaly scan, resolve vendors,
              generate a report. Anything that could become a finding stops for your sign-off.
            </p>
            <div className="mt-6 grid grid-cols-1 gap-3 sm:grid-cols-2">
              {STARTERS.map(({ icon: Icon, text }) => (
                <button key={text} type="button" className="suggestion-chip" onClick={() => handleSend(text)}>
                  <span className="suggestion-chip-icon">
                    <Icon size={16} strokeWidth={1.75} aria-hidden="true" />
                  </span>
                  <span className="pt-1">{text}</span>
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {data?.map((message, index) => (
          <CopilotMessageBubble
            key={message.id}
            message={message}
            engagementId={engagementId}
            messagesKey={messagesKey}
            isResolved={data
              .slice(index + 1)
              .some((later) => later.run_id !== null && later.run_id === message.run_id)}
          />
        ))}
        {sendMessage.isPending ? (
          <>
            {sendMessage.variables && !data?.some((m) => m.content === sendMessage.variables) ? (
              <div className="copilot-message copilot-message-user">
                <div className="copilot-bubble">
                  <p>{sendMessage.variables}</p>
                </div>
              </div>
            ) : null}
            <div className="copilot-message copilot-message-assistant" role="status">
              <span className="copilot-avatar">
                <Sparkle size={22} thinking />
              </span>
              <div className="copilot-bubble grid gap-2.5 pt-1.5" aria-label="Thinking">
                <div className="copilot-thinking-bar w-full" />
                <div className="copilot-thinking-bar w-4/5" />
                <div className="copilot-thinking-bar w-3/5" />
              </div>
            </div>
          </>
        ) : null}
        <div ref={scrollAnchorRef} />
      </div>

      {sendMessage.error ? (
        <div className="mb-3">
          <ErrorNotice error={sendMessage.error} />
        </div>
      ) : null}
      {uploadDocument.error ? (
        <div className="mb-3">
          <ErrorNotice error={uploadDocument.error} />
        </div>
      ) : null}

      <div className="copilot-composer-dock">
        <form
          className="copilot-composer"
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            className="hidden"
            aria-label="Attach a document"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) uploadDocument.mutate(file);
            }}
          />
          <button
            type="button"
            className="icon-btn"
            onClick={() => fileInputRef.current?.click()}
            disabled={uploadDocument.isPending}
            aria-label="Attach a document"
            title={uploadDocument.isPending ? "Uploading…" : "Attach a document"}
          >
            <Paperclip size={18} strokeWidth={1.75} aria-hidden="true" />
          </button>
          <textarea
            ref={composerRef}
            className="copilot-composer-input"
            placeholder="Ask AuditMind"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                handleSend();
              }
            }}
            rows={1}
            aria-label="Message AI Copilot"
          />
          <button
            className="send-btn"
            type="submit"
            disabled={sendMessage.isPending || draft.trim().length === 0}
            aria-label="Send"
          >
            <ArrowUp size={20} strokeWidth={2} aria-hidden="true" />
          </button>
        </form>
        <p className="copilot-disclaimer">
          AuditMind drafts and retrieves — a person signs off every finding before it counts.
        </p>
      </div>
    </div>
  );
}

function CopilotMessageBubble({
  message,
  engagementId,
  messagesKey,
  isResolved,
}: {
  message: CopilotMessage;
  engagementId: string;
  messagesKey: string[];
  isResolved: boolean;
}) {
  const isUser = message.role === "user";
  const awaitingReview =
    message.message_type === "run_reference" &&
    message.run_id !== null &&
    message.metadata?.run_status === "awaiting_human_review" &&
    !isResolved;

  return (
    <div
      className={`copilot-message ${isUser ? "copilot-message-user" : "copilot-message-assistant"}`}
    >
      {!isUser ? (
        <span className="copilot-avatar">
          <Sparkle size={22} />
        </span>
      ) : null}
      <div className="copilot-bubble">
        {message.message_type === "action_result" ? (
          <div className="copilot-action-tag">
            <Zap size={12} strokeWidth={2} aria-hidden="true" />
            Action taken
          </div>
        ) : null}
        <ReactMarkdown>{message.content}</ReactMarkdown>
        {awaitingReview ? (
          <CopilotCheckpointCard
            engagementId={engagementId}
            message={message}
            messagesKey={messagesKey}
          />
        ) : null}
      </div>
    </div>
  );
}

function CopilotCheckpointCard({
  engagementId,
  message,
  messagesKey,
}: {
  engagementId: string;
  message: CopilotMessage;
  messagesKey: string[];
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [reason, setReason] = useState("");

  const resolve = useMutation({
    mutationFn: (decision: HitlDecision) =>
      bffPost<CopilotMessage>(
        `/api/bff/engagements/${engagementId}/copilot/messages/${message.id}/resolve`,
        { decision, reason: reason.trim() || undefined },
      ),
    onSuccess: (_result, decision) => {
      toast.show(`Checkpoint ${DECISION_LABEL[decision]}.`);
      void queryClient.invalidateQueries({ queryKey: messagesKey });
    },
  });

  return (
    <div className="notice warn copilot-checkpoint mt-4">
      <div className="mb-2">Waiting on your review before anything is published.</div>
      <input
        className="field"
        placeholder="Reason (required for reject/edit)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        aria-label="Reason"
      />
      <div className="mt-2.5 flex flex-wrap gap-2.5">
        <button
          className="btn btn-primary"
          onClick={() => resolve.mutate("approve")}
          disabled={resolve.isPending}
        >
          Approve
        </button>
        <button
          className="btn"
          onClick={() => resolve.mutate("edit")}
          disabled={resolve.isPending || reason.trim().length === 0}
        >
          Edit
        </button>
        <button
          className="btn btn-danger"
          onClick={() => resolve.mutate("reject")}
          disabled={resolve.isPending || reason.trim().length === 0}
        >
          Reject
        </button>
      </div>
      {resolve.error ? (
        <div className="mt-3">
          <ErrorNotice error={resolve.error} />
        </div>
      ) : null}
    </div>
  );
}
