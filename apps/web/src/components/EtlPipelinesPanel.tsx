"use client";

/**
 * ETL pipelines tab — Spark SQL medallion pipelines (Phase 7).
 *
 * Every row is a real `etl.*` row from the BFF: pipeline definitions with
 * their stages and schedules, run history with per-stage row counts and
 * data-quality outcomes, and the stored Spark SQL text itself (fetched
 * verbatim per stage). The engine label is honest: `sqlite-compat` means the
 * same SQL ran against an in-memory SQLite database because PySpark is not
 * installed in this process — never a claim that a live Spark cluster ran.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import { etlEngineLabel, etlRunSummary } from "@/lib/etl";
import type { EtlPipeline, EtlRun } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

export function EtlPipelinesPanel({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [selectedPipelineId, setSelectedPipelineId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [sqlView, setSqlView] = useState<{ stage: string; sql: string } | null>(null);

  const pipelinesQuery = useQuery({
    queryKey: ["etl-pipelines", engagementId],
    queryFn: () =>
      bffGet<EtlPipeline[]>(`/api/bff/engagements/${engagementId}/etl/pipelines`),
  });
  const runsQuery = useQuery({
    queryKey: ["etl-runs", engagementId],
    queryFn: () => bffGet<EtlRun[]>(`/api/bff/engagements/${engagementId}/etl/runs`),
  });
  const engineQuery = useQuery({
    queryKey: ["etl-engine", engagementId],
    queryFn: () =>
      bffGet<{ engine: string; spark_available: boolean; note: string }>(
        `/api/bff/engagements/${engagementId}/etl/engine`,
      ),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["etl-pipelines", engagementId] });
    void queryClient.invalidateQueries({ queryKey: ["etl-runs", engagementId] });
  };

  const seedExample = useMutation({
    mutationFn: () =>
      bffPost<EtlPipeline>(`/api/bff/engagements/${engagementId}/etl/example`, {}),
    onSuccess: (pipeline) => {
      invalidate();
      toast.show(`Example pipeline “${pipeline.name}” is ready.`);
    },
  });
  const runPipeline = useMutation({
    mutationFn: (pipelineId: string) =>
      bffPost<EtlRun>(
        `/api/bff/engagements/${engagementId}/etl/pipelines/${pipelineId}/run`,
        {},
      ),
    onSuccess: (run) => {
      invalidate();
      setSelectedRunId(run.id);
      toast.show(
        run.status === "succeeded"
          ? `Pipeline run succeeded on ${etlEngineLabel(run.engine)}.`
          : `Pipeline run failed: ${run.error ?? "unknown error"}`,
      );
    },
  });
  const rerun = useMutation({
    mutationFn: (runId: string) =>
      bffPost<EtlRun>(`/api/bff/engagements/${engagementId}/etl/runs/${runId}/rerun`, {}),
    onSuccess: (run) => {
      invalidate();
      setSelectedRunId(run.id);
      toast.show("Re-run started — a new run row was created from the current bronze data.");
    },
  });
  const toggleActive = useMutation({
    mutationFn: ({ pipelineId, active }: { pipelineId: string; active: boolean }) =>
      bffPost<EtlPipeline>(
        `/api/bff/engagements/${engagementId}/etl/pipelines/${pipelineId}/activate`,
        { is_active: active },
      ),
    onSuccess: () => invalidate(),
  });
  const showSql = useMutation({
    mutationFn: ({ pipelineId, stage }: { pipelineId: string; stage: string }) =>
      bffGet<{ stage_name: string; sql: string }>(
        `/api/bff/engagements/${engagementId}/etl/pipelines/${pipelineId}/sql/${stage}`,
      ),
    onSuccess: (result) => setSqlView({ stage: result.stage_name, sql: result.sql }),
  });

  if (pipelinesQuery.isLoading || runsQuery.isLoading) return <SkeletonCards count={2} />;
  if (pipelinesQuery.error)
    return <ErrorNotice error={pipelinesQuery.error} />;
  if (runsQuery.error) return <ErrorNotice error={runsQuery.error} />;

  const pipelines = pipelinesQuery.data ?? [];
  const runs = runsQuery.data ?? [];
  const selectedRun = runs.find((r) => r.id === selectedRunId) ?? runs[0] ?? null;
  const selectedPipeline =
    pipelines.find((p) => p.id === selectedPipelineId) ?? pipelines[0] ?? null;

  return (
    <div className="panel-stack">
      <div>
        <h2>ETL pipelines — Spark SQL</h2>
        <p className="lede mt-1">
          Medallion pipelines (bronze → silver → gold) over this engagement&apos;s own
          evidence. Each stage runs one stored Spark SQL file; the engine is{" "}
          {engineQuery.data ? (
            <strong>{etlEngineLabel(engineQuery.data.engine as EtlRun["engine"])}</strong>
          ) : (
            "loading…"
          )}
          . {engineQuery.data?.note ?? ""}
        </p>
        <div className="mt-3 flex gap-2">
          <button type="button" onClick={() => seedExample.mutate()} disabled={seedExample.isPending}>
            {seedExample.isPending ? "Seeding…" : "Seed example medallion pipeline"}
          </button>
        </div>
      </div>

      {pipelines.length === 0 ? (
        <p className="muted">
          No pipelines yet — seed the example pipeline to run the medallion flow over this
          engagement&apos;s documents, chunks, transactions, and findings.
        </p>
      ) : (
        <table className="data" aria-label="ETL pipeline definitions">
          <thead>
            <tr>
              <th>Pipeline</th>
              <th>Schedule</th>
              <th>Next run</th>
              <th>Stages</th>
              <th>Status</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {pipelines.map((pipeline) => (
              <tr
                key={pipeline.id}
                className={selectedPipeline?.id === pipeline.id ? "row-selected" : undefined}
                onClick={() => setSelectedPipelineId(pipeline.id)}
              >
                <td>
                  <div className="font-medium">{pipeline.name}</div>
                  <div className="muted text-xs mono">{pipeline.key}</div>
                </td>
                <td className="mono text-xs">{pipeline.schedule_cron ?? "manual"}</td>
                <td className="text-xs">
                  {pipeline.next_run_at
                    ? new Date(pipeline.next_run_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })
                    : "—"}
                </td>
                <td>{pipeline.stages.length}</td>
                <td>{pipeline.is_active ? "active" : "deactivated"}</td>
                <td>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      disabled={!pipeline.is_active || runPipeline.isPending}
                      onClick={(e) => {
                        e.stopPropagation();
                        runPipeline.mutate(pipeline.id);
                      }}
                    >
                      Run
                    </button>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleActive.mutate({
                          pipelineId: pipeline.id,
                          active: !pipeline.is_active,
                        });
                      }}
                    >
                      {pipeline.is_active ? "Deactivate" : "Activate"}
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {selectedPipeline ? (
        <section>
          <h3>Stages — {selectedPipeline.name}</h3>
          <p className="muted text-[13px]">
            {selectedPipeline.description} Sources:{" "}
            {selectedPipeline.source_dataset_keys.join(", ") || "—"}.
          </p>
          <table className="data mt-2" aria-label="Pipeline stages">
            <thead>
              <tr>
                <th>Stage</th>
                <th>Layer</th>
                <th>Target table</th>
                <th>DQ checks</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {selectedPipeline.stages.map((stage) => (
                <tr key={stage.name}>
                  <td className="mono text-xs">{stage.name}</td>
                  <td>{stage.kind}</td>
                  <td className="mono text-xs">{stage.target_table}</td>
                  <td>{stage.dq_checks.map((c) => c.name).join(", ") || "—"}</td>
                  <td>
                    <button
                      type="button"
                      onClick={() =>
                        showSql.mutate({ pipelineId: selectedPipeline.id, stage: stage.name })
                      }
                    >
                      View SQL
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {sqlView ? (
            <div className="mt-3">
              <h4 className="font-medium">Spark SQL — {sqlView.stage}</h4>
              <pre className="mono overflow-auto rounded border p-3 text-xs">{sqlView.sql}</pre>
            </div>
          ) : null}
        </section>
      ) : null}

      <section>
        <h3>Run history</h3>
        {runs.length === 0 ? (
          <p className="muted">No runs yet.</p>
        ) : (
          <table className="data" aria-label="ETL runs">
            <thead>
              <tr>
                <th>Status</th>
                <th>Engine</th>
                <th>Stages</th>
                <th>DQ</th>
                <th>Duration</th>
                <th>Started</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => {
                const summary = etlRunSummary(run);
                return (
                  <tr
                    key={run.id}
                    className={selectedRun?.id === run.id ? "row-selected" : undefined}
                    onClick={() => setSelectedRunId(run.id)}
                  >
                    <td>
                      <span className={`status-${run.status}`}>{run.status}</span>
                      {run.error ? (
                        <div className="muted text-xs">{run.error}</div>
                      ) : null}
                    </td>
                    <td className="text-xs">{etlEngineLabel(run.engine)}</td>
                    <td>
                      {summary.succeeded} ok · {summary.failed} failed ·{" "}
                      {summary.skipped} skipped
                    </td>
                    <td>
                      {summary.dqPassed}/{summary.dqTotal} passed
                      {summary.dqFailed.length > 0 ? (
                        <div className="muted text-xs">{summary.dqFailed.join(", ")}</div>
                      ) : null}
                    </td>
                    <td>{run.duration_ms === null ? "—" : `${run.duration_ms} ms`}</td>
                    <td className="text-xs">
                      {run.started_at ? new Date(run.started_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
                    </td>
                    <td>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          rerun.mutate(run.id);
                        }}
                      >
                        Re-run
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </section>

      {selectedRun ? (
        <section>
          <h3>Run detail — {selectedRun.status}</h3>
          <table className="data" aria-label="Run stage results">
            <thead>
              <tr>
                <th>Stage</th>
                <th>Target</th>
                <th>Rows</th>
                <th>Duration</th>
                <th>Sample</th>
              </tr>
            </thead>
            <tbody>
              {selectedRun.stage_results.map((stage) => (
                <tr key={stage.stage_name}>
                  <td className="mono text-xs">{stage.stage_name}</td>
                  <td className="mono text-xs">{stage.target_table}</td>
                  <td>{stage.row_count ?? "—"}</td>
                  <td>{stage.duration_ms} ms</td>
                  <td className="mono text-xs">
                    {stage.sample_rows.length > 0
                      ? JSON.stringify(stage.sample_rows[0])
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {selectedRun.dq_results.length > 0 ? (
            <table className="data mt-3" aria-label="Run data-quality results">
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Stage</th>
                  <th>Passed</th>
                  <th>Actual</th>
                  <th>Threshold</th>
                </tr>
              </thead>
              <tbody>
                {selectedRun.dq_results.map((check) => (
                  <tr key={`${check.stage_name}:${check.check_name}`}>
                    <td className="mono text-xs">{check.check_name}</td>
                    <td className="mono text-xs">{check.stage_name}</td>
                    <td>{check.passed ? "yes" : "no"}</td>
                    <td>{check.actual ?? "—"}</td>
                    <td>
                      {check.operator} {check.threshold}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
