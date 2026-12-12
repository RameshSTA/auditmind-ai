"use client";

/**
 * Monitoring — real liveness/readiness of both backend services (apps/api and
 * agent-orchestrator), checked live, plus links out to Grafana and Prometheus
 * when they are configured.
 * Deliberately does not embed Grafana panels or scrape Prometheus metrics into this page: an
 * iframe embed or a hand-rolled metrics widget would either need Grafana anonymous-embed auth
 * wired up (not done) or duplicate a real dashboard that already exists — this links to the real
 * thing instead of building a worse copy of it. The links come from
 * NEXT_PUBLIC_GRAFANA_URL / NEXT_PUBLIC_PROMETHEUS_URL; when neither is set the cards are
 * hidden and the page says so, instead of pointing at localhost that is dead on any
 * non-local deployment.
 *
 * The platform-status banner and "last checked" timestamps are computed client-side from this
 * same poll (`dataUpdatedAt` is TanStack Query's own record of when the last successful fetch
 * landed) — nothing here is a fabricated uptime percentage or a history this page never measured.
 * When the agent kill-switch is engaged, a banner says so here — Monitoring is where operators
 * look first — with a link to the Governance kill-switch tab, which owns the control.
 */
import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BarChart3, CheckCircle2, Gauge, Server, XCircle } from "lucide-react";

import { bffGet, bffPost } from "@/lib/client-api";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { RunProvenancePanel } from "@/components/ProvenancePanel";
import { SubagentActivityPanel } from "@/components/SubagentActivityPanel";
import type { AgentRoleDef, AgentRunSummary, KillSwitchState, RunStep } from "@/lib/types";

interface ServiceHealth {
  name: string;
  healthy: boolean;
  ready: boolean;
  error: string | null;
}

interface SystemHealth {
  services: ServiceHealth[];
}

const SERVICE_LABELS: Record<string, string> = {
  api: "API",
  "agent-orchestrator": "Agent Orchestrator",
};

const SERVICE_DESCRIPTIONS: Record<string, string> = {
  api: "Core backend — identity, ingestion, risk, reporting, retrieval, knowledge graph.",
  "agent-orchestrator": "The 9-agent LangGraph runtime behind Ray.",
};

/** Grafana / Prometheus are optional deployments — configured through public env, never
 * hardcoded to localhost, which is dead on any non-local deployment. */
const GRAFANA_URL = process.env.NEXT_PUBLIC_GRAFANA_URL ?? "";
const PROMETHEUS_URL = process.env.NEXT_PUBLIC_PROMETHEUS_URL ?? "";

export function MonitoringPanel({ engagementId }: { engagementId?: string }) {
  const { data, isLoading, error, dataUpdatedAt } = useQuery({
    queryKey: ["system-health"],
    queryFn: () => bffGet<SystemHealth>("/api/bff/system/health"),
    refetchInterval: 15000,
  });

  // Kill-switch state, shared with the Governance panel's query cache. A failed
  // fetch (e.g. a role that cannot read it) is silent here — the banner only
  // renders when the state was actually read and is active.
  const killSwitchQuery = useQuery({
    queryKey: ["kill-switch"],
    queryFn: () => bffGet<KillSwitchState>("/api/bff/admin/kill-switch"),
    refetchInterval: 15000,
    retry: false,
  });
  const killSwitchActive = killSwitchQuery.data?.active === true;

  const allOperational = data?.services.every((s) => s.healthy && s.ready) ?? null;
  const downCount = data?.services.filter((s) => !s.healthy || !s.ready).length ?? 0;

  return (
    <div className="panel-stack">
      {killSwitchActive ? (
        <div className="status-banner status-banner-down" role="alert">
          <AlertTriangle size={18} strokeWidth={2} aria-hidden="true" />
          <span className="font-medium">
            Agent kill-switch is ENGAGED — new agent runs, resumes, Ray turns and LLM calls
            are halted
            {killSwitchQuery.data?.reason ? ` (${killSwitchQuery.data.reason})` : ""}.
          </span>
          {engagementId ? (
            <Link
              className="ml-auto underline"
              href={`/engagements/${engagementId}/workspace/governance?tab=killswitch`}
            >
              Manage in Governance
            </Link>
          ) : null}
        </div>
      ) : null}
      <section>
        <h2>Service health</h2>
        <p className="lede mt-1">
          Live liveness (<span className="mono">/healthz</span>) and readiness (
          <span className="mono">/readyz</span>) checks, re-run every 15 seconds — not a cached or
          assumed status.
        </p>

        {isLoading ? <SkeletonCards count={2} /> : null}
        {error ? (
          <div className="mt-4">
            <ErrorNotice error={error} />
          </div>
        ) : null}

        {data ? (
          <>
            <div className={`status-banner mt-4 ${allOperational ? "status-banner-ok" : "status-banner-down"}`}>
              {allOperational ? (
                <CheckCircle2 size={18} strokeWidth={2} aria-hidden="true" />
              ) : (
                <AlertTriangle size={18} strokeWidth={2} aria-hidden="true" />
              )}
              <span className="font-medium">
                {allOperational
                  ? "All systems operational"
                  : `${downCount} of ${data.services.length} service(s) need attention`}
              </span>
              {dataUpdatedAt ? (
                <span className="mono ml-auto text-xs opacity-75">
                  Checked {new Date(dataUpdatedAt).toLocaleTimeString("en-AU", { hour: "numeric", minute: "2-digit" })}
                </span>
              ) : null}
            </div>

            <div className="mt-3 grid gap-3">
              {data.services.map((service) => {
                const operational = service.healthy && service.ready;
                return (
                  <div key={service.name} className="card service-card">
                    <div className="flex items-start gap-3">
                      <span className={`service-icon ${operational ? "service-icon-ok" : "service-icon-down"}`}>
                        <Server size={16} strokeWidth={1.75} aria-hidden="true" />
                      </span>
                      <div>
                        <div className="font-semibold text-ink">{SERVICE_LABELS[service.name] ?? service.name}</div>
                        <div className="muted mt-0.5 text-[13px]">
                          {SERVICE_DESCRIPTIONS[service.name] ?? "—"}
                        </div>
                      </div>
                    </div>
                    <div className="service-card-status">
                      <span className={service.healthy ? "status-completed" : "status-failed"}>
                        {service.healthy ? (
                          <CheckCircle2 size={13} strokeWidth={2} className="mr-1 inline" aria-hidden="true" />
                        ) : (
                          <XCircle size={13} strokeWidth={2} className="mr-1 inline" aria-hidden="true" />
                        )}
                        {service.healthy ? "Healthy" : "Down"}
                      </span>
                      <span className={service.ready ? "status-completed" : "status-failed"}>
                        {service.ready ? "Ready" : "Not ready"}
                      </span>
                      {service.error ? <span className="muted text-xs">{service.error}</span> : null}
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        ) : null}
      </section>

      {engagementId ? <AgentRunsSection engagementId={engagementId} /> : null}

      <section>
        <h2>Dashboards &amp; metrics</h2>
        <p className="lede mt-1">
          Full request/trace/metric detail lives in Grafana and Prometheus — real tools, not
          reimplemented here.
        </p>
        {GRAFANA_URL === "" && PROMETHEUS_URL === "" ? (
          <p className="muted mt-3">
            Grafana and Prometheus are not configured for this deployment — set
            NEXT_PUBLIC_GRAFANA_URL and NEXT_PUBLIC_PROMETHEUS_URL to link them here. The
            service health above is still live.
          </p>
        ) : (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {GRAFANA_URL !== "" ? (
              <a className="card service-link-card" href={GRAFANA_URL} target="_blank" rel="noopener noreferrer">
                <span className="service-icon service-icon-neutral">
                  <BarChart3 size={16} strokeWidth={1.75} aria-hidden="true" />
                </span>
                <div>
                  <div className="font-semibold text-ink">Grafana</div>
                  <div className="muted text-[13px]">Traces, dashboards, and service metrics.</div>
                </div>
              </a>
            ) : null}
            {PROMETHEUS_URL !== "" ? (
              <a className="card service-link-card" href={PROMETHEUS_URL} target="_blank" rel="noopener noreferrer">
                <span className="service-icon service-icon-neutral">
                  <Gauge size={16} strokeWidth={1.75} aria-hidden="true" />
                </span>
                <div>
                  <div className="font-semibold text-ink">Prometheus</div>
                  <div className="muted text-[13px]">Raw metrics and alerting rules.</div>
                </div>
              </a>
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}

/* ------------------------------------------------------- agent runs (Phase 7) */

function AgentRunsSection({ engagementId }: { engagementId: string }) {
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const toast = useToast();
  const queryClient = useQueryClient();

  const runsQuery = useQuery({
    queryKey: ["agent-runs", engagementId],
    queryFn: () =>
      bffGet<AgentRunSummary[]>(`/api/bff/engagements/${engagementId}/agent-runs`),
  });
  const stepsQuery = useQuery({
    queryKey: ["agent-run-steps", engagementId, selectedRunId],
    queryFn: () =>
      bffGet<RunStep[]>(
        `/api/bff/engagements/${engagementId}/agent-runs/${selectedRunId}/steps`,
      ),
    enabled: selectedRunId !== null,
  });
  const rolesQuery = useQuery({
    queryKey: ["agent-roles", engagementId],
    queryFn: () => bffGet<AgentRoleDef[]>(`/api/bff/engagements/${engagementId}/agent-roles`),
  });

  const runs = runsQuery.data ?? [];
  const selectedRun = runs.find((r) => r.id === selectedRunId) ?? null;
  const killable =
    selectedRun !== null &&
    (selectedRun.status === "running" ||
      selectedRun.status === "awaiting_human_review");

  const killRun = useMutation({
    mutationFn: (runId: string) =>
      bffPost<{ outcome: string; run_id: string; status: string }>(
        `/api/bff/engagements/${engagementId}/agent-runs/${runId}/kill`,
        { reason: "Killed from the monitoring panel." },
      ),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({
        queryKey: ["agent-runs", engagementId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["agent-run-steps", engagementId, selectedRunId],
      });
      toast.show(
        result.outcome === "killed"
          ? "Run killed — its partial step trace is preserved below."
          : `Run already ${result.status} — nothing was killed.`,
      );
    },
  });

  return (
    <section>
      <h2>Agent runs</h2>
      <p className="lede mt-1">
        The multi-agent runtime&apos;s runs for this engagement, with the durable step trace
        for each run — one row per graph node, with wall-clock duration and output keys
        (never values, which stay in the LangGraph checkpoint).
      </p>

      {rolesQuery.data ? (
        <p className="muted text-[13px]">
          Roles: {rolesQuery.data.map((r) => r.name).join(", ")}.
        </p>
      ) : null}

      {runsQuery.isPending ? (
        <SkeletonCards count={1} />
      ) : runsQuery.isError ? (
        <ErrorNotice error={runsQuery.error} />
      ) : runs.length === 0 ? (
        <p className="muted">No agent runs yet — start one from Ray.</p>
      ) : (
        <table className="data" aria-label="Agent runs">
          <thead>
            <tr>
              <th>Use case</th>
              <th>Status</th>
              <th>Task</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr
                key={run.id}
                className={selectedRun?.id === run.id ? "row-selected" : undefined}
                onClick={() => setSelectedRunId(run.id)}
              >
                <td className="mono text-xs">{run.use_case}</td>
                <td>
                  <span className={`status-${run.status}`}>{run.status}</span>
                </td>
                <td>{run.task}</td>
                <td className="text-xs">
                  {run.created_at ? new Date(run.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {selectedRun ? (
        <div className="mt-3">
          <h3>Step trace — {selectedRun.use_case}</h3>
          {selectedRun.status === "killed" ? (
            <p className="muted mt-1 text-[13px]">
              Killed by the kill-switch. The steps below are the partial
              results preserved from before the kill — the halted{" "}
              <span className="mono">kill_switch</span> step marks where the
              run stopped.
            </p>
          ) : null}
          {killable ? (
            <div className="mt-2">
              <button
                type="button"
                disabled={killRun.isPending}
                onClick={() => killRun.mutate(selectedRun.id)}
              >
                {killRun.isPending ? "Killing…" : "Kill this run"}
              </button>
              {killRun.isError && <ErrorNotice error={killRun.error} />}
            </div>
          ) : null}
          {stepsQuery.isPending ? (
            <SkeletonCards count={1} />
          ) : stepsQuery.isError ? (
            <ErrorNotice error={stepsQuery.error} />
          ) : (stepsQuery.data ?? []).length === 0 ? (
            <p className="muted">No steps recorded for this run.</p>
          ) : (
            <table className="data" aria-label="Run step trace">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Node</th>
                  <th>Status</th>
                  <th>Duration</th>
                  <th>Output keys</th>
                </tr>
              </thead>
              <tbody>
                {(stepsQuery.data ?? []).map((step) => (
                  <tr key={step.id}>
                    <td>{step.sequence}</td>
                    <td className="mono text-xs">{step.node_name}</td>
                    <td>
                      <span className={`status-${step.status}`}>{step.status}</span>
                      {step.error ? (
                        <div className="muted text-xs">{step.error}</div>
                      ) : null}
                    </td>
                    <td>{step.duration_ms === null ? "—" : `${step.duration_ms} ms`}</td>
                    <td className="mono text-xs">{step.output_keys.join(", ") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <RunProvenancePanel engagementId={engagementId} runId={selectedRun.id} />
          <div className="mt-3">
            <h3>Subagent activity — {selectedRun.use_case}</h3>
            <p className="lede mt-1">
              The specialist subagents on this run — explorer, reviewer, and
              adjudicator — each in their own context, returning a summary to
              the orchestrator.
            </p>
            <SubagentActivityPanel
              engagementId={engagementId}
              runId={selectedRun.id}
            />
          </div>
        </div>
      ) : null}
    </section>
  );
}
