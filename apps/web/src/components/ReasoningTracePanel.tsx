"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet } from "@/lib/client-api";
import type { ReasoningTrace } from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * "How did Ray reason about this?" — the summarised reasoning trace
 * stored with a finding (Wave 5). The trace is a *summary*, never raw
 * chain-of-thought verbatim: what was considered, what was ruled out
 * and why, the confidence, and what would change the conclusion. An
 * abstained trace says so plainly — abstaining is a correct outcome,
 * not a failure.
 */
export function ReasoningTracePanel({
  engagementId,
  findingId,
  initialData,
  defaultOpen = false,
}: {
  engagementId: string;
  findingId: string;
  initialData?: ReasoningTrace[];
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const { data, isLoading, error } = useQuery({
    queryKey: ["finding-reasoning", engagementId, findingId],
    queryFn: () =>
      bffGet<ReasoningTrace[]>(
        `/api/bff/engagements/${engagementId}/findings/${findingId}/reasoning`,
      ),
    initialData,
  });
  const traces = data ?? [];

  return (
    <div className="mt-3 border-t pt-3">
      <button
        type="button"
        className="btn"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        {open ? "Hide reasoning" : "How did Ray reason about this?"}
        {traces.length > 0 ? ` (${traces.length})` : ""}
      </button>
      {open ? (
        <div className="mt-2">
          {isLoading ? <SkeletonCards count={1} /> : null}
          {error ? <ErrorNotice error={error} /> : null}
          {!isLoading && !error && traces.length === 0 ? (
            <p className="muted">
              No reasoning trace recorded for this finding yet — traces are
              stored when Ray submits a draft finding.
            </p>
          ) : null}
          {traces.map((trace) => (
            <article key={trace.id} className="card mt-2">
              <div className="flex items-center gap-2">
                <strong>{trace.step_name}</strong>
                <span className="muted text-xs">effort {trace.effort}</span>
                {trace.model_alias ? (
                  <span className="muted text-xs">· {trace.model_alias}</span>
                ) : null}
                {trace.abstained ? (
                  <span className="status-rejected">abstained</span>
                ) : (
                  <span className="muted text-xs">
                    · confidence {(trace.confidence * 100).toFixed(0)}%
                  </span>
                )}
              </div>
              <p className="mb-1 mt-1.5">{trace.summary}</p>
              {trace.considered.length > 0 ? (
                <div className="mt-2">
                  <h4 className="text-sm font-semibold">Considered</h4>
                  <ul className="list-disc pl-5">
                    {trace.considered.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {trace.ruled_out.length > 0 ? (
                <div className="mt-2">
                  <h4 className="text-sm font-semibold">Ruled out</h4>
                  <ul className="list-disc pl-5">
                    {trace.ruled_out.map((ruled) => (
                      <li key={ruled.claim}>
                        {ruled.claim} — {ruled.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {trace.what_would_change ? (
                <p className="muted mt-2">
                  What would change this: {trace.what_would_change}
                </p>
              ) : null}
              <p className="muted mt-1 text-xs">
                {trace.thinking_tokens.toLocaleString("en-AU")} thinking tokens ·{" "}
                {new Date(trace.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}
              </p>
            </article>
          ))}
        </div>
      ) : null}
    </div>
  );
}
