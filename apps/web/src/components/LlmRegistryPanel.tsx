"use client";

/**
 * LLM model registry — the governed multi-model registry (Wave 1).
 *
 * Every LLM model version the gateway can serve: its pinned vendor model id, alias and
 * Champion/Challenger role, status, prompt version, eval scores, approver, deployed-at and
 * rollback target. Production callers load the alias, never a version — so promoting a
 * version is one alias update, and rolling back is one alias update back.
 *
 * Promotion is gated: the agent requires a recorded eval run whose citation
 * precision/recall, abstention rate, cost per task and latency pass the thresholds, plus a
 * named approver. Shadow runs log results without showing them; a canary challenger takes
 * a share of traffic (5% to start) before it can become Champion. A version whose vendor
 * model id drifted from the gateway config is flagged (`gateway_match: false`) — the
 * registry and the gateway must agree, and a mismatch is visible, never silent.
 *
 * Prices shown here are INDEX figures from the gateway config (secondary aggregators,
 * Nov–Dec 2026) — re-check the vendor rate card before budgeting against them.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import type { LlmModelVersion } from "@/lib/types";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";

function formatScore(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toFixed(2);
}

function formatCost(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `$${value.toFixed(4)}`;
}

export function LlmRegistryPanel() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [alias, setAlias] = useState("");
  const [vendorModelId, setVendorModelId] = useState("");
  const [provider, setProvider] = useState("");
  const [residency, setResidency] = useState("global");
  const [notes, setNotes] = useState("");
  const [trafficVersionId, setTrafficVersionId] = useState("");
  const [trafficShare, setTrafficShare] = useState(5);
  const [approver, setApprover] = useState("");
  const [promoteVersionId, setPromoteVersionId] = useState("");

  const versionsQuery = useQuery({
    queryKey: ["llm-model-versions"],
    queryFn: () => bffGet<LlmModelVersion[]>("/api/bff/models"),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["llm-model-versions"] });

  const create = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      bffPost<LlmModelVersion>("/api/bff/models", body),
    onSuccess: () => {
      setAlias("");
      setVendorModelId("");
      setProvider("");
      setNotes("");
      toast.show("Model version registered as a dev challenger.");
      invalidate();
    },
    onError: (err) => toast.show(err instanceof Error ? err.message : "Create failed."),
  });

  const action = useMutation({
    mutationFn: ({
      versionId,
      action: name,
      body,
    }: {
      versionId: string;
      action: string;
      body: Record<string, unknown>;
    }) =>
      bffPost<LlmModelVersion>(`/api/bff/models/${versionId}/${name}`, body),
    onSuccess: (_version, { action: name }) => {
      toast.show(
        name === "promote"
          ? "Model version promoted — the alias now serves it."
          : name === "rollback"
            ? "Rolled back — the alias serves the previous version again."
            : name === "archive"
              ? "Model version archived."
              : name === "stage"
                ? "Model version staged — record an eval run before promoting."
                : "Traffic share updated.",
      );
      invalidate();
    },
    onError: (err) => toast.show(err instanceof Error ? err.message : "Action failed."),
  });

  const versions = versionsQuery.data ?? [];
  const champions = versions.filter((v) => v.alias_role === "champion");

  return (
    <div className="panel-stack">
      <p className="muted">
        The governed LLM registry. Production callers load the alias, never a version — so
        promoting a version is one alias update, and rolling back is one alias update back.
        Promotion needs a passing eval run on the held-out golden set plus a named
        approver. Prices are INDEX figures — re-check the vendor rate card before
        budgeting against them.
      </p>
      {versionsQuery.isPending && <SkeletonCards />}
      {versionsQuery.isError && <ErrorNotice error={versionsQuery.error} />}
      {versionsQuery.data !== undefined && (
        <>
          <table className="data" aria-label="LLM model registry">
            <thead>
              <tr>
                <th>Alias</th>
                <th>Vendor model</th>
                <th>Provider</th>
                <th>Status</th>
                <th>Role</th>
                <th>Traffic</th>
                <th>Eval scores</th>
                <th>Approver</th>
                <th>Deployed</th>
                <th>Gateway</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {versions.map((v) => (
                <tr key={v.id}>
                  <td className="mono text-xs">{v.alias}</td>
                  <td className="mono text-xs">{v.vendor_model_id}</td>
                  <td>{v.provider}</td>
                  <td>{v.status}</td>
                  <td>{v.alias_role}</td>
                  <td>{v.traffic_share}%</td>
                  <td>
                    {v.eval_scores
                      ? [
                          `precision ${formatScore(v.eval_scores.citation_precision)}`,
                          `recall ${formatScore(v.eval_scores.citation_recall)}`,
                          `abstention ${formatScore(v.eval_scores.abstention_rate)}`,
                          `cost/task ${formatCost(v.eval_scores.cost_per_task_usd)}`,
                          `p95 ${v.eval_scores.latency_p95_ms == null ? "—" : `${Math.round(v.eval_scores.latency_p95_ms)} ms`}`,
                        ].join(" · ")
                      : "—"}
                  </td>
                  <td>{v.approver ?? "—"}</td>
                  <td>
                    {v.deployed_at ? new Date(v.deployed_at).toLocaleDateString("en-AU", { dateStyle: "medium" }) : "—"}
                  </td>
                  <td>
                    {v.gateway_match === false ? (
                      <span className="text-risk-critical">drift — check gateway</span>
                    ) : (
                      "match"
                    )}
                  </td>
                  <td>
                    <div className="flex gap-2">
                      {v.status === "dev" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            action.mutate({ versionId: v.id, action: "stage", body: {} })
                          }
                        >
                          Stage
                        </button>
                      )}
                      {v.status === "staging" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => setPromoteVersionId(v.id)}
                        >
                          Promote…
                        </button>
                      )}
                      {v.status === "prod" && v.alias_role === "challenger" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => setPromoteVersionId(v.id)}
                        >
                          Promote…
                        </button>
                      )}
                      {v.rollback_target_id && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            action.mutate({
                              versionId: v.id,
                              action: "rollback",
                              body: { approver: approver || "auditor" },
                            })
                          }
                        >
                          Roll back
                        </button>
                      )}
                      {v.status !== "archived" && v.alias_role !== "champion" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            action.mutate({
                              versionId: v.id,
                              action: "archive",
                              body: {},
                            })
                          }
                        >
                          Archive
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {champions.length === 0 ? (
            <p className="muted mt-2">
              No prod champion is registered for any alias — production callers have no
              version to load.
            </p>
          ) : null}
        </>
      )}

      {promoteVersionId ? (
        <div className="card mt-3 max-w-[560px]">
          <h3>Promote version</h3>
          <p className="muted mt-1.5">
            Promotion needs a passing eval run on the held-out golden set (citation
            precision/recall, abstention on canary questions, cost per task, latency) and a
            named approver. The previous champion becomes the rollback target.
          </p>
          <div className="grid gap-3">
            <label className="text-[13px]">
              <span className="muted block">Approver (named human)</span>
              <input
                className="field mt-1"
                value={approver}
                onChange={(e) => setApprover(e.target.value)}
                placeholder="e.g. Ramesh Shrestha"
              />
            </label>
            <div className="flex gap-2">
              <button
                type="button"
                className="btn btn-primary"
                disabled={approver.trim() === ""}
                onClick={() => {
                  action.mutate({
                    versionId: promoteVersionId,
                    action: "promote",
                    body: { approver: approver.trim() },
                  });
                  setPromoteVersionId("");
                }}
              >
                Promote
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => setPromoteVersionId("")}
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      ) : null}

      <div className="card mt-3 max-w-[560px]">
        <h3>Register a challenger version</h3>
        <p className="muted mt-1.5">
          A new version starts as a dev challenger at 0% traffic. Stage it, record an eval
          run, then promote it — or canary it at 5% first.
        </p>
        <div className="grid gap-3">
          <label className="text-[13px]">
            <span className="muted block">Alias</span>
            <input
              className="field mt-1"
              value={alias}
              onChange={(e) => setAlias(e.target.value)}
              placeholder="audit-primary"
            />
          </label>
          <label className="text-[13px]">
            <span className="muted block">Vendor model id (pinned, with date)</span>
            <input
              className="field mt-1"
              value={vendorModelId}
              onChange={(e) => setVendorModelId(e.target.value)}
              placeholder="claude-sonnet-5-5-20261101"
            />
          </label>
          <div className="flex gap-4">
            <label className="text-[13px]">
              <span className="muted block">Provider</span>
              <input
                className="field mt-1"
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
                placeholder="anthropic"
              />
            </label>
            <label className="text-[13px]">
              <span className="muted block">Residency</span>
              <select
                className="field mt-1"
                value={residency}
                onChange={(e) => setResidency(e.target.value)}
              >
                <option value="global">Global</option>
                <option value="au">AU (Bedrock au. route)</option>
              </select>
            </label>
          </div>
          <label className="text-[13px]">
            <span className="muted block">Notes</span>
            <input
              className="field mt-1"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn btn-primary"
            disabled={alias.trim() === "" || vendorModelId.trim() === ""}
            onClick={() =>
              create.mutate({
                alias: alias.trim(),
                vendor_model_id: vendorModelId.trim(),
                provider: provider.trim() || "anthropic",
                residency,
                notes: notes.trim() || null,
              })
            }
          >
            Register challenger
          </button>
        </div>
      </div>

      <div className="card mt-3 max-w-[560px]">
        <h3>Canary traffic</h3>
        <p className="muted mt-1.5">
          Give a staging or prod challenger a share of traffic (5% to start). Shadow
          results are logged, not shown; canary results are shown alongside the
          champion&apos;s.
        </p>
        <div className="grid gap-3">
          <label className="text-[13px]">
            <span className="muted block">Version</span>
            <select
              className="field mt-1"
              value={trafficVersionId}
              onChange={(e) => setTrafficVersionId(e.target.value)}
            >
              <option value="">Select a challenger…</option>
              {versions
                .filter(
                  (v) =>
                    v.alias_role === "challenger" &&
                    (v.status === "staging" || v.status === "prod"),
                )
                .map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.alias} — {v.vendor_model_id} ({v.status})
                  </option>
                ))}
            </select>
          </label>
          <label className="text-[13px]">
            <span className="muted block">Traffic share (0–100%)</span>
            <input
              className="field mt-1"
              type="number"
              min={0}
              max={100}
              value={trafficShare}
              onChange={(e) => setTrafficShare(Number(e.target.value))}
            />
          </label>
          <button
            type="button"
            className="btn btn-primary"
            disabled={trafficVersionId === ""}
            onClick={() =>
              action.mutate({
                versionId: trafficVersionId,
                action: "traffic",
                body: { traffic_share: trafficShare },
              })
            }
          >
            Set traffic share
          </button>
        </div>
      </div>
    </div>
  );
}
