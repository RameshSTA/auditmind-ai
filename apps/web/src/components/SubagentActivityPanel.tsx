"use client";

import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { SubagentActivity } from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * Subagent activity for one agent run (Wave 5): the explorer (cheap
 * tier), reviewer (read-only challenger), and adjudicator (high-risk
 * findings / disagreements only) each run in their own context and
 * return a summary to the orchestrator. A challenge is shown, never
 * hidden — a challenged finding is a finding that needs a human look.
 */
export function SubagentActivityPanel({
  engagementId,
  runId,
  initialData,
}: {
  engagementId: string;
  runId: string;
  initialData?: SubagentActivity[];
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["run-subagents", engagementId, runId],
    queryFn: () =>
      bffGet<SubagentActivity[]>(
        `/api/bff/engagements/${engagementId}/agent-runs/${runId}/subagents`,
      ),
    initialData,
  });
  const activities = data ?? [];

  if (isLoading) return <SkeletonCards count={1} />;
  if (error) return <ErrorNotice error={error} />;
  if (activities.length === 0) {
    return <p className="muted">No subagent activity on this run yet.</p>;
  }

  return (
    <div className="grid gap-3">
      {activities.map((activity) => (
        <article key={activity.id} className="card">
          <div className="flex items-center gap-2">
            <strong className="capitalize">{activity.role}</strong>
            <span className="muted text-xs">· {activity.model_alias}</span>
            <span
              className={
                activity.verdict === "challenge"
                  ? "status-rejected"
                  : activity.verdict === "abstain"
                    ? "status-draft"
                    : "status-confirmed"
              }
            >
              {activity.verdict}
            </span>
            <span className="muted text-xs">
              · confidence {(activity.confidence * 100).toFixed(0)}%
            </span>
          </div>
          <p className="mb-1 mt-1.5">{activity.summary}</p>
          {activity.challenge_notes ? (
            <p className="mt-1">
              <strong>Challenge:</strong> {activity.challenge_notes}
            </p>
          ) : null}
          <p className="muted mt-1 text-xs">
            Task: {activity.task} ·{" "}
            {new Date(activity.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}
          </p>
        </article>
      ))}
    </div>
  );
}
