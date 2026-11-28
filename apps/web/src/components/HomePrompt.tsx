"use client";

/**
 * Home prompt — the Gemini-style entry point: a gradient greeting, one large pill prompt box, and
 * suggestion cards. Submitting routes to the chosen engagement's AI Copilot with the prompt in the
 * URL (`?q=`), where CopilotPanel sends it as a real message — there is no separate "home chat"
 * backend, so this never pretends to answer on its own.
 *
 * Every suggestion maps to something the Copilot can actually do today (copilot_reference.py):
 * run the anomaly scan, compute risk scores, resolve vendors, generate a report, or start an
 * evidence-grounded investigation that stops for human sign-off.
 */
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ArrowUp, FileText, Network, ScanSearch, ShieldAlert } from "lucide-react";

import { bffGet } from "@/lib/client-api";
import type { Membership } from "@/lib/types";
import { Sparkle } from "@/components/Logo";

const SUGGESTIONS = [
  { icon: ScanSearch, text: "Run the anomaly scan and summarize the riskiest transactions" },
  { icon: ShieldAlert, text: "Investigate possible duplicate payments to Meridian Logistics" },
  { icon: Network, text: "Resolve vendor identities and flag related-party links" },
  { icon: FileText, text: "Generate a draft report of confirmed findings" },
] as const;

export function HomePrompt({ firstName }: { firstName: string }) {
  const router = useRouter();
  const [prompt, setPrompt] = useState("");
  const [engagementId, setEngagementId] = useState<string>("");
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const { data: engagements } = useQuery({
    queryKey: ["engagements"],
    queryFn: () => bffGet<Membership[]>("/api/bff/engagements"),
  });

  useEffect(() => {
    const first = engagements?.[0];
    if (!engagementId && first) setEngagementId(first.engagement_id);
  }, [engagements, engagementId]);

  // Auto-grow the textarea like Gemini's prompt box, capped by CSS max-height.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [prompt]);

  const canSend = prompt.trim().length > 0 && engagementId !== "";

  function submit(text: string) {
    const q = text.trim();
    if (!q || !engagementId) return;
    router.push(`/engagements/${engagementId}/copilot?q=${encodeURIComponent(q)}`);
  }

  return (
    <section className="mx-auto max-w-[820px] pb-6 pt-6 sm:pt-12">
      <h1 className="hero-greeting fade-in-up" style={{ "--stagger": "0ms" } as React.CSSProperties}>
        <span className="ai-gradient-text">Hello, {firstName}</span>
      </h1>
      <p className="hero-sub fade-in-up mt-1" style={{ "--stagger": "80ms" } as React.CSSProperties}>
        What should we audit today?
      </p>

      <form
        className="prompt-box fade-in-up mt-8"
        style={{ "--stagger": "160ms" } as React.CSSProperties}
        onSubmit={(e) => {
          e.preventDefault();
          submit(prompt);
        }}
      >
        <textarea
          ref={inputRef}
          className="prompt-input"
          rows={1}
          placeholder="Ask AuditMind about your evidence, risks or vendors"
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit(prompt);
            }
          }}
          aria-label="Ask AuditMind"
        />
        <div className="prompt-toolbar">
          <Sparkle size={16} />
          {engagements && engagements.length > 0 ? (
            <select
              className="prompt-select"
              value={engagementId}
              onChange={(e) => setEngagementId(e.target.value)}
              aria-label="Engagement to ask about"
            >
              {engagements.map((m) => (
                <option key={m.engagement_id} value={m.engagement_id}>
                  {m.name}
                </option>
              ))}
            </select>
          ) : (
            <span className="px-3 text-[13px] text-ink-muted">No engagement assigned yet</span>
          )}
          <div className="flex-1" />
          <button type="submit" className="send-btn" disabled={!canSend} aria-label="Send">
            <ArrowUp size={20} strokeWidth={2} />
          </button>
        </div>
      </form>

      <div
        className="fade-in-up mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2"
        style={{ "--stagger": "240ms" } as React.CSSProperties}
      >
        {SUGGESTIONS.map(({ icon: Icon, text }) => (
          <button
            key={text}
            type="button"
            className="suggestion-chip"
            disabled={!engagementId}
            onClick={() => submit(text)}
          >
            <span className="suggestion-chip-icon">
              <Icon size={16} strokeWidth={1.75} aria-hidden="true" />
            </span>
            <span className="pt-1">{text}</span>
          </button>
        ))}
      </div>
    </section>
  );
}
