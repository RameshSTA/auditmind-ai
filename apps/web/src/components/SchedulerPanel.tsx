"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { bffGet, bffPost } from "@/lib/client-api";
import type { SchedulerJob, SchedulerRun } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { ErrorNotice, SkeletonCards } from "@/components/ui";

/**
 * Wave C — scheduled jobs + run history.
 *
 * The jobs table aggregates the real job tables (Xero, QuickBooks, MYOB
 * sync every 24h and digest every 168h) plus the synthetic retention job
 * (every 168h) — with status, next run and last error. The runs table is
 * the recorded history of the scheduler entry point itself
 * (`scripts/run_scheduler.py`, driven by launchd on the Mac): which job
 * ran, when, what happened, and the error when it failed. A job appears
 * here only when its job-table row exists — nothing claims to be scheduled
 * when it is not.
 */
export function SchedulerPanel({ engagementId }: { engagementId: string }) {
  return (
    <div className="panel-stack">
      <JobsSection engagementId={engagementId} />
      <RunsSection engagementId={engagementId} />
    </div>
  );
}

const KIND_LABELS: Record<string, string> = {
  sync: "Sync",
  monitoring: "Monitoring re-scan",
  digest: "Weekly digest",
  retention: "Retention enforcement",
};

function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

function formatWhen(value: string | null): string {
  return value ? new Date(value).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—";
}

function JobsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["scheduler-jobs", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ jobs: SchedulerJob[] }>(
        `/api/bff/engagements/${engagementId}/scheduler/jobs`,
      ),
  });
  const runDue = useMutation({
    mutationFn: () =>
      bffPost<{
        outcomes: { status: string }[];
        retention_run: SchedulerRun | null;
      }>(`/api/bff/engagements/${engagementId}/scheduler/run-due`, {}),
    onSuccess: (result) => {
      const succeeded = result.outcomes.filter(
        (outcome) => outcome.status === "succeeded",
      ).length;
      toast.show(
        `${succeeded} of ${result.outcomes.length} due job${result.outcomes.length === 1 ? "" : "s"} succeeded` +
          (result.retention_run
            ? `; retention ${result.retention_run.status}.`
            : "; retention not due."),
      );
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({
        queryKey: ["scheduler-runs", engagementId],
      });
    },
    onError: (err) => toast.show(`Run due failed: ${err.message}`),
  });

  return (
    <section className="panel" aria-labelledby="scheduler-jobs-heading">
      <h2 id="scheduler-jobs-heading">Scheduled jobs</h2>
      <p className="panel-lede">
        Sync runs every 24 hours, the digest every 168 hours, and retention
        enforcement every 168 hours. Jobs retry with backoff; after five
        failures a job stops and the failure is audited. The scheduler entry
        point runs on the Mac via launchd (one pass per hour) — this page
        shows what it actually ran, not what was merely configured.
      </p>
      <button
        type="button"
        className="button"
        disabled={runDue.isPending}
        onClick={() => runDue.mutate()}
      >
        Run due jobs now
      </button>
      {isLoading && <SkeletonCards />}
      {error && <ErrorNotice error={error} />}
      {data && data.jobs.length === 0 && (
        <p className="muted">
          No jobs scheduled yet — jobs appear when a Xero, QuickBooks or MYOB
          organisation is connected.
        </p>
      )}
      {data && data.jobs.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Source</th>
              <th>Job</th>
              <th>Interval</th>
              <th>Status</th>
              <th>Next run</th>
              <th>Retries</th>
              <th>Last error</th>
            </tr>
          </thead>
          <tbody>
            {data.jobs.map((job) => (
              <tr key={`${job.source}-${job.kind}-${job.job_id ?? "synthetic"}`}>
                <td>{job.source}</td>
                <td>{kindLabel(job.kind)}</td>
                <td>{job.interval_hours}h</td>
                <td>{job.status}</td>
                <td>{formatWhen(job.next_run_at)}</td>
                <td>{job.retry_count}</td>
                <td>{job.last_error ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function RunsSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["scheduler-runs", engagementId],
    queryFn: () =>
      bffGet<{ runs: SchedulerRun[] }>(
        `/api/bff/engagements/${engagementId}/scheduler/runs`,
      ),
  });

  return (
    <section className="panel" aria-labelledby="scheduler-runs-heading">
      <h2 id="scheduler-runs-heading">Run history</h2>
      <p className="panel-lede">
        Every scheduler pass, newest first — including the retention passes,
        which run for all engagements at once. A failed run shows its error
        here; a retry shows as “retrying” until it succeeds or fails
        terminally after five attempts.
      </p>
      {isLoading && <SkeletonCards />}
      {error && <ErrorNotice error={error} />}
      {data && data.runs.length === 0 && (
        <p className="muted">
          No scheduler runs recorded yet — the first pass is recorded as soon
          as the launchd job (or “Run due jobs now”) executes.
        </p>
      )}
      {data && data.runs.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Job</th>
              <th>Status</th>
              <th>Started</th>
              <th>Duration</th>
              <th>Detail / error</th>
            </tr>
          </thead>
          <tbody>
            {data.runs.map((run) => (
              <tr key={run.id}>
                <td>{run.kind}</td>
                <td>{run.status}</td>
                <td>{formatWhen(run.started_at)}</td>
                <td>
                  {run.duration_ms !== null ? `${run.duration_ms} ms` : "—"}
                </td>
                <td>{run.error ?? run.detail ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
