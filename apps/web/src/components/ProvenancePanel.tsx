"use client";

/**
 * Provenance panel — the reusable "show me exactly how this AI output was produced" view.
 * One panel, two sources: a run's full provenance (steps, prompt versions, guardrail flags,
 * human decisions, evaluation score, AI config snapshot, usage, latest standing eval) or a
 * Ray message's provenance (model + router prompt, guardrail outcome, link to the run's
 * provenance). Every piece is read from persisted data; a missing piece renders as missing,
 * never as an invented value.
 */
import React from "react";
import { useQuery } from "@tanstack/react-query";

import { bffGet } from "@/lib/client-api";
import type { RayMessageProvenance, RunProvenance } from "@/lib/types";
import { ErrorNotice } from "@/components/ui";

export function RunProvenancePanel({
  engagementId,
  runId,
}: {
  engagementId: string;
  runId: string;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["run-provenance", engagementId, runId],
    queryFn: () =>
      bffGet<RunProvenance>(
        `/api/bff/engagements/${engagementId}/agent-runs/${runId}/provenance`,
      ),
  });

  if (isLoading) return <p className="muted mt-3">Loading provenance…</p>;
  if (error)
    return (
      <div className="mt-3">
        <ErrorNotice error={error} />
      </div>
    );
  if (!data) return null;
  return <RunProvenanceView provenance={data} />;
}

export function RunProvenanceView({ provenance }: { provenance: RunProvenance }) {
  const used = Object.entries(provenance.prompt_versions_used);
  const active = Object.entries(provenance.active_prompt_versions);
  const configAtRun = provenance.ai_config_at_run_time;
  return (
    <div className="mt-3">
      <h3>Provenance — how this run was produced</h3>
      <dl className="mt-2 grid gap-2 text-[13px]">
        <ProvenanceRow label="Status" value={provenance.status} />
        <ProvenanceRow
          label="Evaluation score"
          value={
            provenance.evaluation_score === null
              ? "— (no evaluation score recorded)"
              : provenance.evaluation_score.toFixed(2)
          }
        />
        <ProvenanceRow
          label="Prompt versions used"
          value={
            used.length === 0
              ? "— (recorded per node from this run's checkpoint; older runs predate it)"
              : used.map(([role, version]) => `${role}: ${version}`).join(", ")
          }
        />
        <ProvenanceRow
          label="Active prompt versions now"
          value={
            active.length === 0
              ? "—"
              : active
                  .map(
                    ([role, v]) =>
                      `${role}: v${String(v.version ?? "?")} (${String(v.version_id ?? "?")})`,
                  )
                  .join(", ")
          }
        />
        <ProvenanceRow
          label="Guardrail flags"
          value={
            provenance.guardrail_flags.length === 0
              ? "None recorded"
              : `${provenance.guardrail_flags.length} flag(s) — see the step trace`
          }
        />
        <ProvenanceRow
          label="Human decisions"
          value={
            provenance.hitl_decisions.length === 0
              ? "None yet"
              : provenance.hitl_decisions
                  .map(
                    (d) =>
                      `${d.decision ?? "pending"}${d.reviewer_id ? ` by ${d.reviewer_id.slice(0, 8)}…` : ""}${d.reason ? ` — ${d.reason}` : ""}`,
                  )
                  .join("; ")
          }
        />
        <ProvenanceRow
          label="AI config at run time"
          value={
            configAtRun === null
              ? "Not recorded (this run predates config snapshots); current settings are shown below"
              : [
                  `model ${String(configAtRun.model_primary ?? "?")}`,
                  `top-K ${String(configAtRun.top_k ?? "?")}`,
                  `strictness ${String(configAtRun.guardrail_strictness ?? "?")}`,
                  `temperature ${String(configAtRun.temperature ?? "?")}`,
                ].join(" · ")
          }
        />
        <ProvenanceRow
          label="Usage since run start"
          value={
            `${provenance.usage_since_run_start.total_calls} calls, ` +
            `${provenance.usage_since_run_start.total_tokens} tokens` +
            (provenance.usage_since_run_start.total_cost_usd === null
              ? " · cost unknown (unpriced model)"
              : ` · $${provenance.usage_since_run_start.total_cost_usd.toFixed(4)}`)
          }
        />
        {provenance.usage_since_run_start.models.length > 0 ? (
          <ProvenanceRow
            label="Usage by model"
            value={provenance.usage_since_run_start.models
              .map(
                (m) =>
                  `${m.model_alias}: ${m.calls} call${m.calls === 1 ? "" : "s"}` +
                  (m.cost_usd === null ? ", cost unknown" : `, $${m.cost_usd.toFixed(4)}`) +
                  (m.fallback_calls > 0
                    ? `, ${m.fallback_calls} fallback${m.fallback_calls === 1 ? "" : "s"}`
                    : ""),
              )
              .join("; ")}
          />
        ) : null}
        <ProvenanceRow
          label="Latest standing eval"
          value={
            provenance.latest_standing_eval === null
              ? "No standing eval run yet"
              : `${String(provenance.latest_standing_eval.pass_count ?? "?")}/${String(provenance.latest_standing_eval.case_count ?? "?")} cases passed` +
                (typeof provenance.latest_standing_eval.created_at === "string"
                  ? ` · ${new Date(provenance.latest_standing_eval.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}`
                  : "")
          }
        />
      </dl>
    </div>
  );
}

export function RayMessageProvenancePanel({
  engagementId,
  messageId,
}: {
  engagementId: string;
  messageId: string;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["ray-message-provenance", engagementId, messageId],
    queryFn: () =>
      bffGet<RayMessageProvenance>(
        `/api/bff/engagements/${engagementId}/ray/messages/${messageId}/provenance`,
      ),
  });

  if (isLoading) return <p className="muted mt-2">Loading provenance…</p>;
  if (error)
    return (
      <div className="mt-2">
        <ErrorNotice error={error} />
      </div>
    );
  if (!data) return null;
  return (
    <div className="mt-2 text-[13px]">
      <dl className="grid gap-1.5">
        <ProvenanceRow label="Model" value={data.model ?? "—"} />
        <ProvenanceRow label="Router prompt" value={data.router_prompt ?? "—"} />
        <ProvenanceRow
          label="Guardrail"
          value={
            data.guardrail ?? (data.pii_redacted ? "PII redacted" : "No guardrail action")
          }
        />
        {data.run_id ? (
          <ProvenanceRow
            label="Investigation run"
            value={`${data.run_id.slice(0, 8)}… — ${data.run_status ?? "unknown status"}`}
          />
        ) : null}
      </dl>
      {data.run_provenance_path ? (
        <p className="muted mt-1.5">
          Full run provenance is available from the Monitoring tab for run{" "}
          <span className="mono">{data.run_id?.slice(0, 8)}…</span>.
        </p>
      ) : null}
    </div>
  );
}

function ProvenanceRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-wrap gap-x-3">
      <dt className="muted w-44 shrink-0">{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}
