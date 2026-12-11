"use client";

/**
 * Pipelines panel — the visual run history for this engagement's ingestion
 * pipeline (Phase 2).
 *
 * Every row is a real `ingestion.pipeline_runs` row from
 * `GET /api/bff/engagements/[id]/pipeline-runs`: status, stage, rows in /
 * deduped, chunks created, and duration (started → finished; a still-running
 * run shows its stage instead of a duration, never a fabricated number).
 * Failed runs show the stored error verbatim and can be re-run idempotently;
 * retention archives old runs (never deletes them); the embedding queue below
 * is the engagement-wide `retrieval.embedding_jobs` list with retry for failed
 * jobs. A running run streams its status over SSE (Phase 6) instead of polling:
 * the panel opens one `EventSource` for the newest running run and patches
 * that row in the query cache from each event; when the run finishes, the
 * stream closes and the row shows its final state.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type { DataQualityReport, EmbeddingJob, PipelineRun } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { EtlPipelinesPanel } from "@/components/EtlPipelinesPanel";

type PipelinesTab = "ingestion" | "etl";

function durationMs(run: PipelineRun): number | null {
  if (!run.finished_at) return null;
  const ms = new Date(run.finished_at).getTime() - new Date(run.started_at).getTime();
  return Number.isFinite(ms) && ms >= 0 ? ms : null;
}

function formatDuration(run: PipelineRun): string {
  const ms = durationMs(run);
  if (ms === null) return `— ${run.stage}`;
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function PipelinesPanel({ engagementId }: { engagementId: string }) {
  const [tab, setTab] = useState<PipelinesTab>("ingestion");
  const toast = useToast();
  const queryClient = useQueryClient();
  const [includeArchived, setIncludeArchived] = useState(false);
  const [retainDays, setRetainDays] = useState(90);

  const runsQuery = useQuery({
    queryKey: ["pipeline-runs", engagementId, includeArchived],
    queryFn: () =>
      bffGet<PipelineRun[]>(
        `/api/bff/engagements/${engagementId}/pipeline-runs${
          includeArchived ? "?include_archived=true" : ""
        }`,
      ),
  });
  const jobsQuery = useQuery({
    queryKey: ["embedding-jobs", engagementId],
    queryFn: () =>
      bffGet<EmbeddingJob[]>(`/api/bff/engagements/${engagementId}/embedding-jobs`),
  });

  const rerun = useMutation({
    mutationFn: (runId: string) =>
      bffPost<{ was_rerun: boolean; run: PipelineRun }>(
        `/api/bff/engagements/${engagementId}/pipeline-runs/${runId}/rerun`,
      ),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["pipeline-runs", engagementId] });
      toast.show(
        result.was_rerun
          ? "Re-run started — the run is being re-processed from its stored file."
          : "That run already succeeded or is running, so nothing was re-processed.",
      );
    },
  });
  const retention = useMutation({
    mutationFn: () =>
      bffPost<{ retain_days: number; newly_archived: number; still_visible: number }>(
        `/api/bff/engagements/${engagementId}/pipeline-runs/retention`,
        { retain_days: retainDays },
      ),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["pipeline-runs", engagementId] });
      toast.show(
        `${result.newly_archived} run${result.newly_archived === 1 ? "" : "s"} archived; ` +
          `${result.still_visible} still visible.`,
      );
    },
  });
  const retryJob = useMutation({
    mutationFn: (jobId: string) =>
      bffPost<EmbeddingJob>(
        `/api/bff/engagements/${engagementId}/embedding-jobs/${jobId}/retry`,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["embedding-jobs", engagementId] });
      toast.show("Embedding job retried — it is running again in the background.");
    },
  });

  // Live status for the newest running run (Phase 6 SSE). One EventSource,
  // opened only while a run is in flight; each event patches that row in
  // the cache, so the table updates without re-fetching the whole list.
  // On stream error (including a run that no longer exists) the source is
  // closed and the list is refetched once — EventSource would otherwise
  // retry a 404 forever.
  const runningRunId = runsQuery.data?.find(
    (r) => r.status === "running" || r.status === "pending",
  )?.id;
  useEffect(() => {
    if (!runningRunId) return;
    const source = new EventSource(
      `/api/bff/engagements/${engagementId}/pipeline-runs/${runningRunId}/events`,
    );
    source.onmessage = (event) => {
      try {
        const updated = JSON.parse(event.data) as PipelineRun;
        queryClient.setQueryData<PipelineRun[]>(
          ["pipeline-runs", engagementId, includeArchived],
          (old) =>
            old
              ? old.map((run) =>
                  run.id === updated.id ? { ...run, ...updated } : run,
                )
              : old,
        );
      } catch {
        // A malformed event is ignored; the next event (or a refetch)
        // corrects the row. Never crash the panel over one bad frame.
      }
    };
    source.onerror = () => {
      source.close();
      void queryClient.invalidateQueries({ queryKey: ["pipeline-runs", engagementId] });
    };
    return () => source.close();
  }, [engagementId, includeArchived, runningRunId, queryClient]);

  if (runsQuery.isLoading) return <SkeletonCards count={1} />;
  if (runsQuery.error) return <ErrorNotice error={runsQuery.error} />;

  const runs = runsQuery.data ?? [];
  const failed = runs.filter((r) => r.status === "failed").length;
  const succeeded = runs.filter((r) => r.status === "succeeded").length;
  const jobs = jobsQuery.data ?? [];
  const failedJobs = jobs.filter((j) => j.status === "failed").length;

  return (
    <div className="panel-stack">
      <div role="tablist" aria-label="Pipeline surfaces">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "ingestion"}
          onClick={() => setTab("ingestion")}
        >
          Ingestion
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "etl"}
          onClick={() => setTab("etl")}
        >
          ETL — Spark SQL
        </button>
      </div>

      {tab === "etl" && <EtlPipelinesPanel engagementId={engagementId} />}

      {tab === "ingestion" && (
        <>
          <div>
            <h2>Pipelines</h2>
        <p className="muted">
          {runs.length} ingestion run{runs.length === 1 ? "" : "s"} recorded for this engagement —{" "}
          {succeeded} succeeded, {failed} failed. Each run is one document upload, from
          received to chunked; a duplicate upload is a successful no-op, recorded with
          rows deduped instead of a failure.
        </p>
      </div>

      <label>
        <input
          type="checkbox"
          checked={includeArchived}
          onChange={(e) => setIncludeArchived(e.target.checked)}
        />{" "}
        Show archived runs
      </label>

      {runs.length === 0 ? (
        <p className="muted">No pipeline runs yet — upload a document to start one.</p>
      ) : (
        <table className="data mt-4" aria-label="Pipeline runs">
          <thead>
            <tr>
              <th scope="col">Started</th>
              <th scope="col">Status</th>
              <th scope="col">Stage</th>
              <th scope="col">Rows in</th>
              <th scope="col">Deduped</th>
              <th scope="col">Chunks</th>
              <th scope="col">Duration</th>
              <th scope="col">Error</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.id}>
                <td>{new Date(run.started_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}</td>
                <td>
                  <span className={`status-${run.status}`}>{run.status}</span>
                  {run.archived ? " (archived)" : ""}
                </td>
                <td>{run.stage}</td>
                <td>{run.rows_in}</td>
                <td>{run.rows_deduped}</td>
                <td>{run.chunks_created}</td>
                <td>{formatDuration(run)}</td>
                <td>{run.error ?? "—"}</td>
                <td>
                  {run.status === "failed" && (
                    <button
                      type="button"
                      disabled={rerun.isPending}
                      onClick={() => rerun.mutate(run.id)}
                    >
                      Re-run
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {(rerun.isError || retention.isError) && (
        <ErrorNotice error={rerun.isError ? rerun.error : retention.error} />
      )}

      <section aria-label="Retention policy">
        <h3>Retention</h3>
        <p className="muted">
          Archive runs older than a number of days. Archiving never deletes — the run
          history is an audit record — and in-flight runs are never archived. Restricted
          to Compliance Manager and CAE.
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            retention.mutate();
          }}
        >
          <label>
            Retain runs for{" "}
            <input
              type="number"
              min={1}
              value={retainDays}
              onChange={(e) => setRetainDays(Number(e.target.value))}
              aria-label="Retain runs for this many days"
            />{" "}
            days
          </label>{" "}
          <button type="submit" disabled={retention.isPending}>
            {retention.isPending ? "Applying…" : "Apply retention"}
          </button>
        </form>
      </section>

      <section aria-label="Embedding queue">
        <h3>Embedding queue</h3>
        {jobsQuery.isLoading ? (
          <p className="muted">Loading embedding jobs…</p>
        ) : jobsQuery.error ? (
          <ErrorNotice error={jobsQuery.error} />
        ) : jobs.length === 0 ? (
          <p className="muted">No embedding jobs yet — start one from a document.</p>
        ) : (
          <>
            <p className="muted">
              {jobs.length} job{jobs.length === 1 ? "" : "s"} in this engagement, {failedJobs}{" "}
              failed. Failed jobs retry with exponential backoff (2^retries minutes, capped
              at 60); a manual retry runs immediately.
            </p>
            <table className="data" aria-label="Embedding jobs">
              <thead>
                <tr>
                  <th scope="col">Job</th>
                  <th scope="col">Document</th>
                  <th scope="col">Status</th>
                  <th scope="col">Embedded</th>
                  <th scope="col">Retries</th>
                  <th scope="col">Next attempt</th>
                  <th scope="col">Error</th>
                  <th scope="col">Actions</th>
                </tr>
              </thead>
              <tbody>
                {jobs.map((job) => (
                  <tr key={job.job_id}>
                    <td>
                      <code>{job.job_id.slice(0, 8)}</code>
                    </td>
                    <td>
                      <code>{job.document_id.slice(0, 8)}</code>
                    </td>
                    <td>
                      <span className={`status-${job.status}`}>{job.status}</span>
                    </td>
                    <td>{job.embedded_count}</td>
                    <td>{job.retry_count}</td>
                    <td>
                      {job.next_attempt_at
                        ? new Date(job.next_attempt_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })
                        : "—"}
                    </td>
                    <td>{job.error ?? "—"}</td>
                    <td>
                      {job.status === "failed" && (
                        <button
                          type="button"
                          disabled={retryJob.isPending}
                          onClick={() => retryJob.mutate(job.job_id)}
                        >
                          Retry
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {retryJob.isError && <ErrorNotice error={retryJob.error} />}
          </>
        )}
      </section>

      <DataQualityReportsSection engagementId={engagementId} />
        </>
      )}
    </div>
  );
}

function DataQualityReportsSection({ engagementId }: { engagementId: string }) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const reportsQuery = useQuery({
    queryKey: ["data-quality-reports", engagementId],
    queryFn: () =>
      bffGet<DataQualityReport[]>(
        `/api/bff/engagements/${engagementId}/data-quality-reports`,
      ),
  });
  const selectedQuery = useQuery({
    queryKey: ["data-quality-report", engagementId, selectedId],
    queryFn: () =>
      bffGet<DataQualityReport>(
        `/api/bff/engagements/${engagementId}/data-quality-reports/${selectedId}`,
      ),
    enabled: selectedId !== null,
  });

  const reports = reportsQuery.data ?? [];
  const selected = selectedQuery.data ?? reports.find((r) => r.id === selectedId) ?? null;

  return (
    <section aria-label="Data quality reports">
      <h3>Data quality reports</h3>
      <p className="muted">
        Every import batch&apos;s validation outcome — record counts, errors and warnings —
        as recorded by the ingestion pipeline. Select a report to see its issues.
      </p>
      {reportsQuery.isPending ? (
        <p className="muted">Loading data quality reports…</p>
      ) : reportsQuery.isError ? (
        <ErrorNotice error={reportsQuery.error} />
      ) : reports.length === 0 ? (
        <p className="muted">No data quality reports yet — import a batch to create one.</p>
      ) : (
        <table className="data" aria-label="Data quality reports">
          <thead>
            <tr>
              <th scope="col">Batch</th>
              <th scope="col">Records</th>
              <th scope="col">Errors</th>
              <th scope="col">Warnings</th>
              <th scope="col">Valid</th>
              <th scope="col">Created</th>
            </tr>
          </thead>
          <tbody>
            {reports.map((report) => (
              <tr
                key={report.id}
                className={selected?.id === report.id ? "row-selected" : undefined}
                onClick={() => setSelectedId(report.id)}
              >
                <td className="mono">{report.batch_id.slice(0, 8)}…</td>
                <td>{report.total_records}</td>
                <td>{report.error_count}</td>
                <td>{report.warning_count}</td>
                <td>{report.is_valid ? "Yes" : "No"}</td>
                <td className="text-xs">{new Date(report.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selected ? (
        <div className="mt-4">
          <h4>Issues — batch {selected.batch_id.slice(0, 8)}…</h4>
          {selectedQuery.isPending ? (
            <p className="muted">Loading report detail…</p>
          ) : selected.issues.length === 0 ? (
            <p className="muted">No issues recorded for this batch.</p>
          ) : (
            <table className="data" aria-label="Data quality issues">
              <thead>
                <tr>
                  <th scope="col">Record</th>
                  <th scope="col">Field</th>
                  <th scope="col">Code</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Message</th>
                </tr>
              </thead>
              <tbody>
                {selected.issues.map((issue, index) => (
                  <tr key={`${issue.record_index}-${issue.field}-${index}`}>
                    <td>{issue.record_index}</td>
                    <td>{issue.field}</td>
                    <td className="mono">{issue.code}</td>
                    <td>
                      <span className={`status-${issue.severity}`}>{issue.severity}</span>
                    </td>
                    <td>{issue.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      ) : null}
    </section>
  );
}
