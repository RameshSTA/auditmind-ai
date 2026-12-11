"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPatch, bffPost } from "@/lib/client-api";
import type {
  XeroConnectionState,
  XeroDigest,
  XeroJob,
  XeroMonitoringRun,
  XeroQueueItem,
  XeroSetup,
  XeroSyncRun,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { AcfeBenchmarkPanel } from "@/components/AcfeBenchmarkPanel";
import { AnomalyExplanationBox } from "@/components/AnomalyExplanationPanel";
import { ErrorNotice, SeverityChip, SkeletonCards } from "@/components/ui";
import type { FindingSeverity } from "@/lib/types";

/**
 * Wave 2 — Xero live sync (read-first) + continuous monitoring.
 *
 * Sections: connection + setup checklist, sync runs with reconciliation proof,
 * exception queue with triage, weekly digest, scheduled jobs, and the Wave 8
 * ACFE benchmarking view (open alerts measured against the ACFE 2024
 * benchmark — a benchmark, never a prediction).
 *
 * Everything here is read-first: the sync only reads from Xero, and the only
 * writes are triage dispositions and the operator's own connection choices.
 */
export function XeroSyncPanel({ engagementId }: { engagementId: string }) {
  return (
    <div className="panel-stack">
      <ConnectionSection engagementId={engagementId} />
      <SyncRunsSection engagementId={engagementId} />
      <AcfeBenchmarkPanel engagementId={engagementId} />
      <ExceptionQueueSection engagementId={engagementId} />
      <DigestSection engagementId={engagementId} />
      <JobsSection engagementId={engagementId} />
    </div>
  );
}

function ConnectionSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [tier, setTier] = useState("unknown");
  const key = ["xero-connection", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<XeroConnectionState>(
        `/api/bff/engagements/${engagementId}/xero/connection`,
      ),
  });
  const setup = useQuery({
    queryKey: ["xero-setup", engagementId],
    queryFn: () =>
      bffGet<XeroSetup>(`/api/bff/engagements/${engagementId}/xero/setup`),
  });

  const connect = useMutation({
    mutationFn: () =>
      bffPost<{ authorization_url: string }>(
        `/api/bff/engagements/${engagementId}/xero/connect`,
        {},
      ),
    onSuccess: (started) => {
      window.open(started.authorization_url, "_blank", "noopener,noreferrer");
      toast.show("Xero authorisation opened in a new tab.");
    },
    onError: (err) => toast.show(`Connect failed: ${err.message}`),
  });
  const disconnect = useMutation({
    mutationFn: () =>
      bffPost<XeroConnectionState>(
        `/api/bff/engagements/${engagementId}/xero/disconnect`,
        {},
      ),
    onSuccess: () => {
      toast.show("Disconnected from Xero. Tokens deleted; history kept.");
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });
  const saveTier = useMutation({
    mutationFn: () =>
      bffPatch<XeroConnectionState>(
        `/api/bff/engagements/${engagementId}/xero/tier`,
        { tier },
      ),
    onSuccess: (state) => {
      toast.show(`Tier recorded: ${state.connection?.tier ?? tier}.`);
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });

  if (isLoading) return <SkeletonCards />;
  if (error || !data) return <ErrorNotice error={error} />;

  const connection = data.connection;
  return (
    <section className="panel" aria-labelledby="xero-connection-heading">
      <h2 id="xero-connection-heading">Xero connection</h2>
      <p className="panel-lede">
        Live accounting data, read-first — AuditMind reads from Xero and never
        posts back. Syncs are incremental (deltas only), never a full re-pull.
      </p>

      {!data.configured && (
        <p className="muted">
          Xero is not configured here yet. Follow the setup checklist below —
          create the app in the Xero developer portal, then set the credentials
          in the deployment. Nothing is synced until then, and no live sync is
          claimed.
        </p>
      )}
      {data.configured && !data.connected && (
        <p className="muted">
          Configured but not connected. Connect below to authorise AuditMind to
          read this engagement&apos;s Xero organisation.
        </p>
      )}
      {connection && (
        <dl className="kv-grid">
          <dt>Organisation</dt>
          <dd>
            {connection.tenant_name}
            {connection.is_demo_company ? " (demo company)" : ""}
          </dd>
          <dt>Status</dt>
          <dd>{connection.status}</dd>
          <dt>Token health</dt>
          <dd>
            {connection.token_health}
            {connection.access_token_expires_at
              ? ` — access token expires ${new Date(connection.access_token_expires_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}`
              : ""}
          </dd>
          <dt>Refresh token</dt>
          <dd>
            {connection.refresh_token_expires_at
              ? `expires ${new Date(connection.refresh_token_expires_at).toLocaleDateString("en-AU", { dateStyle: "medium" })}`
              : "not set"}
          </dd>
          <dt>Daily budget</dt>
          <dd>
            {connection.daily_calls_used.toLocaleString("en-AU")} of{" "}
            {data.daily_limit.toLocaleString("en-AU")} calls used today
            {data.daily_remaining !== null
              ? ` (${data.daily_remaining.toLocaleString("en-AU")} remaining)`
              : ""}
          </dd>
          <dt>Lock dates</dt>
          <dd>
            {connection.period_lock_date
              ? `period locked to ${connection.period_lock_date}`
              : "no period lock"}
            {connection.end_of_year_lock_date
              ? `; year-end locked to ${connection.end_of_year_lock_date}`
              : ""}
          </dd>
          <dt>Tier</dt>
          <dd>
            {connection.tier} — {connection.tier_source}
          </dd>
          <dt>Last synced</dt>
          <dd>
            {connection.last_synced_at
              ? new Date(connection.last_synced_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })
              : "never"}
          </dd>
          <dt>Scopes</dt>
          <dd>{data.scopes.join(", ") || "none"}</dd>
        </dl>
      )}
      {data.journals && <p className="fine-print">{data.journals}</p>}
      {data.bank_reconciliation && (
        <p className="fine-print">{data.bank_reconciliation}</p>
      )}

      <div className="button-row">
        {connection ? (
          <>
            <button
              type="button"
              className="button button-danger"
              disabled={disconnect.isPending}
              onClick={() => disconnect.mutate()}
            >
              Disconnect
            </button>
          </>
        ) : (
          <button
            type="button"
            className="button button-primary"
            disabled={!data.configured || connect.isPending}
            onClick={() => connect.mutate()}
          >
            Connect to Xero
          </button>
        )}
        {connection && (
          <>
            <label className="inline-field">
              Tier
              <select value={tier} onChange={(e) => setTier(e.target.value)}>
                <option value="unknown">Unknown — conservative 1,000/day</option>
                <option value="starter">Starter — 1,000/day</option>
                <option value="standard">Standard — 5,000/day</option>
                <option value="premium">Premium — 5,000/day + journals</option>
              </select>
            </label>
            <button
              type="button"
              className="button"
              disabled={saveTier.isPending}
              onClick={() => saveTier.mutate()}
            >
              Save tier
            </button>
          </>
        )}
      </div>

      {setup.data && (
        <details className="setup-checklist">
          <summary>Setup checklist — what is configured, what you still need</summary>
          <ul>
            <li>
              Credentials configured: {setup.data.configured ? "yes" : "no"} · Token
              cipher: {setup.data.token_cipher_configured ? "yes" : "no"} · Webhook
              key: {setup.data.webhook_configured ? "yes" : "no"}
            </li>
            <li>
              Redirect URI:{" "}
              <code>{setup.data.redirect_uri ?? "not configured"}</code>
            </li>
            {setup.data.developer_portal_steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
            {setup.data.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function SyncRunsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["xero-sync-runs", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ runs: XeroSyncRun[] }>(
        `/api/bff/engagements/${engagementId}/xero/sync-runs`,
      ),
  });
  const sync = useMutation({
    mutationFn: () =>
      bffPost<XeroSyncRun>(`/api/bff/engagements/${engagementId}/xero/sync`, {}),
    onSuccess: (run) => {
      toast.show(
        run.status === "succeeded"
          ? "Sync completed — reconciliation proof stored with the run."
          : `Sync finished with status: ${run.status}.`,
      );
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({
        queryKey: ["xero-monitoring-queue", engagementId],
      });
    },
    onError: (err) => toast.show(`Sync failed: ${err.message}`),
  });
  const monitoring = useMutation({
    mutationFn: () =>
      bffPost<XeroMonitoringRun>(
        `/api/bff/engagements/${engagementId}/xero/monitoring/run`,
        {},
      ),
    onSuccess: (run) =>
      toast.show(
        `Monitoring re-scan finished: ${run.new_anomaly_count} new exception${run.new_anomaly_count === 1 ? "" : "s"}.`,
      ),
    onError: (err) => toast.show(`Monitoring re-scan failed: ${err.message}`),
  });

  return (
    <section className="panel" aria-labelledby="xero-sync-heading">
      <h2 id="xero-sync-heading">Sync runs — reconciliation proof</h2>
      <p className="panel-lede">
        Every sync records a proof: the count stored for each resource, tied
        back to Xero, plus a trial-balance debit/credit check.
      </p>
      <div className="button-row">
        <button
          type="button"
          className="button button-primary"
          disabled={sync.isPending}
          onClick={() => sync.mutate()}
        >
          Run sync now
        </button>
        <button
          type="button"
          className="button"
          disabled={monitoring.isPending}
          onClick={() => monitoring.mutate()}
        >
          Re-scan monitoring
        </button>
      </div>
      {isLoading && <SkeletonCards />}
      {error && <ErrorNotice error={error} />}
      {data && data.runs.length === 0 && (
        <p className="muted">No syncs yet. Run a sync to pull the latest Xero data.</p>
      )}
      {data &&
        data.runs.map((run) => (
          <article key={run.id} className="sync-run">
            <header>
              <strong>{run.status}</strong>
              <span>
                {run.started_at ? new Date(run.started_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
              </span>
              <span>trigger: {run.trigger}</span>
              {run.duration_ms !== null && <span>{run.duration_ms} ms</span>}
            </header>
            {run.error && <p className="muted">{run.error}</p>}
            {run.reconciliation && (
              <div className="reconciliation">
                <span
                  className={
                    run.reconciliation.balanced
                      ? "badge badge-ok"
                      : "badge badge-warn"
                  }
                >
                  {run.reconciliation.balanced
                    ? "reconciliation balanced"
                    : "reconciliation mismatch — investigate"}
                </span>
                {run.reconciliation.trial_balance_balanced !== null && (
                  <span>
                    trial balance:{" "}
                    {run.reconciliation.trial_balance_balanced
                      ? "debits = credits"
                      : "debits ≠ credits"}
                  </span>
                )}
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Resource</th>
                      <th>Xero count</th>
                      <th>Stored</th>
                      <th>Imported</th>
                      <th>Skipped</th>
                    </tr>
                  </thead>
                  <tbody>
                    {run.resource_results.map((result) => (
                      <tr key={result.resource}>
                        <td>{result.resource}</td>
                        <td>{result.xero_count}</td>
                        <td>{result.stored_count}</td>
                        <td>{result.imported_transactions}</td>
                        <td>{result.skipped_already_imported}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </article>
        ))}
    </section>
  );
}

function ExceptionQueueSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["xero-monitoring-queue", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{
        queue: XeroQueueItem[];
        count: number;
        cost_of_waiting_basis: string;
        triage: string;
      }>(`/api/bff/engagements/${engagementId}/xero/monitoring/queue`),
  });
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const triage = useMutation({
    mutationFn: ({
      anomalyId,
      disposition,
      reason,
    }: {
      anomalyId: string;
      disposition: "true_positive" | "false_positive";
      reason: string;
    }) =>
      bffPost<unknown>(
        `/api/bff/engagements/${engagementId}/anomalies/${anomalyId}/disposition`,
        { disposition, reason },
      ),
    onSuccess: (_result, variables) => {
      toast.show(
        variables.disposition === "true_positive"
          ? "Confirmed as a real issue — moved to findings."
          : "Dismissed as not an issue — your reason feeds the judge.",
      );
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });

  return (
    <section className="panel" aria-labelledby="xero-queue-heading">
      <h2 id="xero-queue-heading">Exception queue — triage first</h2>
      <p className="panel-lede">
        Newly synced data re-runs the rule engine automatically. Work the
        highest-ranked exceptions first; one click dismisses with a reason and
        feeds the judge so it does not fire again.
      </p>
      {isLoading && <SkeletonCards />}
      {error && <ErrorNotice error={error} />}
      {data && data.queue.length === 0 && (
        <p className="muted">No open exceptions from Xero monitoring.</p>
      )}
      {data && data.queue.length > 0 && (
        <>
          <p className="fine-print">{data.cost_of_waiting_basis}</p>
          <p className="fine-print">{data.triage}</p>
          <ul className="queue-list">
            {data.queue.map((item) => (
              <li key={item.anomaly_id} className="queue-item">
                <div className="queue-item-head">
                  <SeverityChip severity={item.severity as FindingSeverity} />
                  <strong>{item.anomaly_type}</strong>
                  <span>{new Date(item.detected_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}</span>
                </div>
                {item.cost_of_waiting && (
                  <p className="fine-print">
                    Cost of waiting: $
                    {String(item.cost_of_waiting.cost_of_waiting_usd ?? "—")}
                    {" after "}
                    {String(item.cost_of_waiting.months_undetected ?? "—")}
                    {" month(s) undetected (ACFE benchmark, not a prediction)"}
                  </p>
                )}
                <AnomalyExplanationBox
                  engagementId={engagementId}
                  anomalyId={item.anomaly_id}
                />
                <label className="inline-field">
                  Reason (required to dismiss)
                  <input
                    type="text"
                    value={reasons[item.anomaly_id] ?? ""}
                    onChange={(e) =>
                      setReasons((prev) => ({
                        ...prev,
                        [item.anomaly_id]: e.target.value,
                      }))
                    }
                    placeholder="e.g. legitimate duplicate — two separate jobs"
                  />
                </label>
                <div className="button-row">
                  <button
                    type="button"
                    className="button"
                    disabled={triage.isPending}
                    onClick={() =>
                      triage.mutate({
                        anomalyId: item.anomaly_id,
                        disposition: "true_positive",
                        reason: "Confirmed from the Xero exception queue.",
                      })
                    }
                  >
                    Confirm issue
                  </button>
                  <button
                    type="button"
                    className="button"
                    disabled={
                      triage.isPending ||
                      !(reasons[item.anomaly_id] ?? "").trim()
                    }
                    onClick={() =>
                      triage.mutate({
                        anomalyId: item.anomaly_id,
                        disposition: "false_positive",
                        reason: (reasons[item.anomaly_id] ?? "").trim(),
                      })
                    }
                  >
                    Not an issue
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function DigestSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["xero-digests", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ digests: XeroDigest[] }>(
        `/api/bff/engagements/${engagementId}/xero/monitoring/digests`,
      ),
  });
  const generate = useMutation({
    mutationFn: () =>
      bffPost<XeroDigest>(
        `/api/bff/engagements/${engagementId}/xero/monitoring/digests`,
        {},
      ),
    onSuccess: (digest) => {
      toast.show(
        `Weekly digest generated: ${digest.total_open} open exception${digest.total_open === 1 ? "" : "s"}.`,
      );
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });

  return (
    <section className="panel" aria-labelledby="xero-digest-heading">
      <h2 id="xero-digest-heading">Weekly digest</h2>
      <p className="panel-lede">
        A weekly digest, not a live firehose. At most 25 exceptions are shown;
        the rest are counted, so the queue never becomes noise.
      </p>
      <button
        type="button"
        className="button"
        disabled={generate.isPending}
        onClick={() => generate.mutate()}
      >
        Generate this week&apos;s digest
      </button>
      {isLoading && <SkeletonCards />}
      {error && <ErrorNotice error={error} />}
      {data && data.digests.length === 0 && (
        <p className="muted">No digests yet.</p>
      )}
      {data &&
        data.digests.map((digest) => (
          <article key={digest.id} className="digest">
            <header>
              <strong>Week of {digest.week_start}</strong>
              <span>
                {digest.total_open} open · {digest.shown} shown
                {digest.overflow_count > 0
                  ? ` · +${digest.overflow_count} more`
                  : ""}
              </span>
            </header>
            <p className="fine-print">{digest.cost_of_waiting_basis}</p>
          </article>
        ))}
    </section>
  );
}

function JobsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = ["xero-jobs", engagementId];
  const { data, isLoading, error } = useQuery({
    queryKey: key,
    queryFn: () =>
      bffGet<{ jobs: XeroJob[] }>(
        `/api/bff/engagements/${engagementId}/xero/jobs`,
      ),
  });
  const runDue = useMutation({
    mutationFn: () =>
      bffPost<{ outcomes: { status: string }[] }>(
        `/api/bff/engagements/${engagementId}/xero/jobs/run-due`,
        {},
      ),
    onSuccess: (result) => {
      const succeeded = result.outcomes.filter(
        (outcome) => outcome.status === "succeeded",
      ).length;
      toast.show(
        `${succeeded} of ${result.outcomes.length} due job${result.outcomes.length === 1 ? "" : "s"} succeeded.`,
      );
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });

  return (
    <section className="panel" aria-labelledby="xero-jobs-heading">
      <h2 id="xero-jobs-heading">Scheduled jobs</h2>
      <p className="panel-lede">
        Sync runs daily, the digest weekly, and the monitoring re-scan after
        every sync. Jobs retry with backoff; after five failures a job stops and
        the failure is audited. The deployment wires its own cron to run due
        jobs — there is no separate scheduler service.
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
        <p className="muted">No jobs scheduled yet — jobs appear when Xero is connected.</p>
      )}
      {data && data.jobs.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Job</th>
              <th>Status</th>
              <th>Next run</th>
              <th>Retries</th>
              <th>Last error</th>
            </tr>
          </thead>
          <tbody>
            {data.jobs.map((job) => (
              <tr key={job.id}>
                <td>{job.kind}</td>
                <td>{job.status}</td>
                <td>
                  {job.next_run_at
                    ? new Date(job.next_run_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })
                    : "—"}
                </td>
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
