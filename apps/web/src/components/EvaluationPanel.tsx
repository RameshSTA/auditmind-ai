"use client";

/**
 * Evaluation — real aggregate analytics over this engagement's agent runs and HITL decisions,
 * plus the standing, labelled evaluation set (Q&A with known answers and the rule engine's
 * per-rule precision/recall) and the engagement's AI settings, which drive the standing
 * re-runs. The run-outcome numbers are straight counts over `agent.runs` /
 * `agent.hitl_interrupts` rows the Ray tab already writes (see agent-orchestrator's
 * application/evaluation.py for the full reasoning); the standing numbers come from the
 * labelled set in agent-orchestrator's `tests/eval/standing_cases.json` and
 * `sample-data/eval-labels.json`.
 */
import React, { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { bffGet, bffPost, bffPut } from "@/lib/client-api";
import { evalMeanCoverage, evalPassRate, latestEvalRun } from "@/lib/engineering";
import {
  formatScore,
  standingBenfordNote,
  standingRuleRows,
} from "@/lib/ai-tools";
import type {
  AiConfig,
  EvalRun,
  EvaluationMetrics,
  LlmModelVersion,
  ModelEvalSummary,
  RuleCatalog,
  StandingCase,
  StandingEvalRun,
} from "@/lib/types";
import { ErrorNotice, StatusText } from "@/components/ui";

function StatusCounts({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  if (entries.length === 0) return <span className="muted">—</span>;
  return (
    <span className="inline-flex flex-wrap gap-2.5">
      {entries.map(([status, count]) => (
        <span key={status}>
          <StatusText status={status} /> <span className="mono">{count}</span>
        </span>
      ))}
    </span>
  );
}

export function EvaluationPanel({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["evaluation-metrics", engagementId],
    queryFn: () => bffGet<EvaluationMetrics>(`/api/bff/engagements/${engagementId}/evaluation`),
  });
  const evalRuns = useQuery({
    queryKey: ["eval-runs", engagementId],
    queryFn: () => bffGet<EvalRun[]>(`/api/bff/engagements/${engagementId}/evals/runs`),
  });

  return (
    <div className="panel-stack">
      <section>
        <h2>Evaluation</h2>
        <p className="lede mt-1">
          How this engagement&apos;s Ray runs are actually going: run outcomes overall and
          per use case, plus how often a human reviewer approves, edits, or rejects a run&apos;s
          draft.
          Every number here is a real count over runs and HITL decisions already recorded on the
          Ray tab — not a benchmark score against any assumed correct answer.
        </p>

        {isLoading ? <p className="muted mt-4">Loading evaluation metrics…</p> : null}
        {error ? (
          <div className="mt-4">
            <ErrorNotice error={error} />
          </div>
        ) : null}

        {data && data.total_runs === 0 ? (
          <p className="muted mt-4">
            No agent runs yet. Start one on the Ray tab to see evaluation metrics here.
          </p>
        ) : null}

        <LatestEvalRunSection
          isLoading={evalRuns.isLoading}
          error={evalRuns.error}
          runs={evalRuns.data}
        />

        <StandingEvalSection engagementId={engagementId} />

        <RuleCatalogSection engagementId={engagementId} />

        <AiSettingsSection engagementId={engagementId} />

        {data && data.total_runs > 0 ? (
          <>
            <div className="mb-8 mt-4 flex flex-wrap gap-10">
              <Metric label="Total runs" value={data.total_runs} />
              <Metric label="HITL checkpoints" value={data.total_interrupts} />
              <Metric label="Awaiting review" value={data.open_interrupts} />
              <Metric label="Reviewed" value={data.resolved_interrupts} />
            </div>

            {data.approval_rate ? (
              <>
                <h3>Approval rate</h3>
                <p className="muted mt-1.5">
                  A non-parametric bootstrap 95% confidence interval, not a raw percentage — a
                  wide interval at this sample size is the statistically honest result, not a
                  placeholder.
                </p>
                <div className="mt-3">
                  <span className="text-3xl font-bold">
                    {(data.approval_rate.point_estimate * 100).toFixed(0)}%
                  </span>
                  <span className="muted ml-2.5">
                    95% CI [{(data.approval_rate.ci_low * 100).toFixed(0)}%,{" "}
                    {(data.approval_rate.ci_high * 100).toFixed(0)}%] · n=
                    {data.approval_rate.sample_size}
                  </span>
                </div>
              </>
            ) : null}

            <h3 className="mt-6">Run outcomes</h3>
            <p className="muted mt-1.5">
              <StatusCounts counts={data.run_status_counts} />
            </p>

            <h3 className="mt-6">By use case</h3>
            {data.use_case_breakdown.length === 0 ? (
              <p className="muted mt-1.5">No runs yet.</p>
            ) : (
              <table className="data mt-1.5">
                <thead>
                  <tr>
                    <th>Use case</th>
                    <th>Outcomes</th>
                  </tr>
                </thead>
                <tbody>
                  {data.use_case_breakdown.map((row) => (
                    <tr key={row.use_case}>
                      <td className="mono">{row.use_case}</td>
                      <td>
                        <StatusCounts counts={row.status_counts} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            <h3 className="mt-6">Reviewer decisions</h3>
            {data.resolved_interrupts === 0 ? (
              <p className="muted mt-1.5">No HITL checkpoints resolved yet.</p>
            ) : (
              <p className="muted mt-1.5">
                <StatusCounts counts={data.decision_counts} />
              </p>
            )}

            {data.recent_reject_edit_reasons.length > 0 ? (
              <>
                <h3 className="mt-6">Recent reject / edit reasons</h3>
                <table className="data mt-1.5">
                  <thead>
                    <tr>
                      <th>Decision</th>
                      <th>Reason</th>
                      <th>Resolved</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recent_reject_edit_reasons.map((interrupt) => (
                      <tr key={interrupt.id}>
                        <td>
                          <StatusText status={interrupt.decision ?? ""} />
                        </td>
                        <td className="muted">{interrupt.reason}</td>
                        <td className="muted">
                          {interrupt.resolved_at
                            ? new Date(interrupt.resolved_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            ) : null}
          </>
        ) : null}
      </section>
    </div>
  );
}

/**
 * Latest persisted retrieval-eval run (citation hygiene over supplied answer/passage cases) —
 * a different lens from the agent-run metrics above, so it gets its own section rather than
 * being folded into them.
 */
function LatestEvalRunSection({
  isLoading,
  error,
  runs,
}: {
  isLoading: boolean;
  error: unknown;
  runs: EvalRun[] | undefined;
}) {
  const latest = runs ? latestEvalRun(runs) : null;
  return (
    <>
      <h3 className="mt-6">Latest retrieval eval run</h3>
      {isLoading ? <p className="muted mt-1.5">Loading eval runs…</p> : null}
      {error ? (
        <div className="mt-1.5">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {!isLoading && !error && !latest ? (
        <p className="muted mt-1.5">No retrieval eval runs yet.</p>
      ) : null}
      {latest ? (
        <p className="muted mt-1.5">
          {(() => {
            const passRate = evalPassRate(latest);
            const coverage = evalMeanCoverage(latest);
            return (
              <>
                {passRate === null
                  ? "No cases evaluated"
                  : `${(passRate * 100).toFixed(0)}% passed (${latest.pass_count}/${latest.case_count} cases)`}{" "}
                · mean citation coverage{" "}
                {coverage === null ? "—" : `${(coverage * 100).toFixed(0)}%`} · LLM judge{" "}
                {latest.judge_available ? "available" : "not available"}.
              </>
            );
          })()}
        </p>
      ) : null}
    </>
  );
}

/**
 * Standing evaluation — the labelled Q&A set and the rule engine's per-rule precision/recall,
 * re-run under the engagement's current AI settings. The test set itself is listed here, and
 * every generated report carries the latest run's numbers with their date.
 */
function StandingEvalSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const casesQuery = useQuery({
    queryKey: ["standing-cases", engagementId],
    queryFn: () =>
      bffGet<StandingCase[]>(`/api/bff/engagements/${engagementId}/evals/standing-cases`),
  });
  const latestQuery = useQuery({
    queryKey: ["standing-latest", engagementId],
    queryFn: () =>
      bffGet<StandingEvalRun>(`/api/bff/engagements/${engagementId}/evals/standing/latest`),
    retry: false,
  });
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [overrideModel, setOverrideModel] = useState("");
  const [evalMode, setEvalMode] = useState("champion");
  const versionsQuery = useQuery({
    queryKey: ["llm-model-versions"],
    queryFn: () => bffGet<LlmModelVersion[]>("/api/bff/models"),
  });
  const byModelQuery = useQuery({
    queryKey: ["evals-by-model", engagementId],
    queryFn: () =>
      bffGet<ModelEvalSummary[]>(
        `/api/bff/engagements/${engagementId}/evals/by-model`,
      ),
  });

  const latest = latestQuery.data ?? null;
  const ruleRows = standingRuleRows(latest);
  const benford = standingBenfordNote(latest);
  const byType = latest?.by_query_type ?? {};
  const aliases = Array.from(
    new Set((versionsQuery.data ?? []).map((v) => v.alias)),
  ).sort();

  async function rerun() {
    setRunning(true);
    setRunError(null);
    try {
      await bffPost<StandingEvalRun>(
        `/api/bff/engagements/${engagementId}/evals/standing/run`,
        {
          ...(overrideModel ? { model_alias: overrideModel } : {}),
          eval_mode: evalMode,
        },
      );
      await queryClient.invalidateQueries({ queryKey: ["standing-latest", engagementId] });
      await queryClient.invalidateQueries({ queryKey: ["evals-by-model", engagementId] });
    } catch (err) {
      setRunError(err instanceof Error ? err.message : "Re-run failed.");
    } finally {
      setRunning(false);
    }
  }

  return (
    <>
      <h3 className="mt-6">Standing evaluation</h3>
      <p className="muted mt-1.5">
        The built-in, labelled evaluation set — Q&amp;A with known answers over the sample
        documents plus the rule engine&apos;s per-rule precision/recall over the 170 labelled
        sample transactions. It re-runs on every AI-settings change (and on demand below),
        under the engagement&apos;s current model and retrieval depth, and the latest run&apos;s
        numbers also appear in every generated report.
      </p>

      {casesQuery.isLoading ? <p className="muted mt-1.5">Loading test set…</p> : null}
      {casesQuery.error ? (
        <div className="mt-1.5">
          <ErrorNotice error={casesQuery.error} />
        </div>
      ) : null}
      {casesQuery.data ? (
        <table className="data mt-1.5" aria-label="Standing evaluation test set">
          <thead>
            <tr>
              <th>Case</th>
              <th>Query</th>
              <th>Type</th>
            </tr>
          </thead>
          <tbody>
            {casesQuery.data.map((c) => (
              <tr key={c.case_id}>
                <td className="mono text-xs">{c.case_id}</td>
                <td>{c.query}</td>
                <td>{c.query_type}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}

      <h3 className="mt-6">Latest standing run</h3>
      {latestQuery.isLoading ? <p className="muted mt-1.5">Loading latest run…</p> : null}
      {latestQuery.error ? (
        <p className="muted mt-1.5">
          No standing eval run yet — run it below to get the first numbers.
        </p>
      ) : null}
      {latest ? (
        <>
          <p className="muted mt-1.5">
            {latest.pass_count}/{latest.case_count} cases passed · top-K {latest.top_k} ·
            answers {latest.answer_available ? "generated" : "not available (no LLM configured)"}
            {" · "}
            {latest.created_at ? new Date(latest.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" }) : "—"}
            {latest.model_alias ? (
              <>
                {" · "}model {latest.model_alias}
                {latest.eval_mode ? ` (${latest.eval_mode})` : ""}
              </>
            ) : null}
          </p>
          <p className="muted mt-1.5">
            Citation precision {formatScore(latest.citation_precision)} · recall{" "}
            {formatScore(latest.citation_recall)} · abstention{" "}
            {formatScore(latest.abstention_rate)} · cost/task{" "}
            {latest.cost_per_task_usd === null || latest.cost_per_task_usd === undefined
              ? "unknown (unpriced model)"
              : `$${latest.cost_per_task_usd.toFixed(4)}`}
            {" · "}latency p50{" "}
            {latest.latency_p50_ms === null || latest.latency_p50_ms === undefined
              ? "—"
              : `${Math.round(latest.latency_p50_ms)} ms`}
            {" / "}p95{" "}
            {latest.latency_p95_ms === null || latest.latency_p95_ms === undefined
              ? "—"
              : `${Math.round(latest.latency_p95_ms)} ms`}
          </p>
          {byModelQuery.data && byModelQuery.data.length > 0 ? (
            <table className="data mt-1.5" aria-label="Per-model evaluation comparison">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Runs</th>
                  <th>Pass rate</th>
                  <th>Citation precision</th>
                  <th>Citation recall</th>
                  <th>Abstention</th>
                  <th>Cost/task</th>
                  <th>Latency p95</th>
                </tr>
              </thead>
              <tbody>
                {byModelQuery.data.map((row) => (
                  <tr key={row.model_alias}>
                    <td className="mono text-xs">{row.model_alias}</td>
                    <td>{row.run_count}</td>
                    <td>{formatScore(row.pass_rate)}</td>
                    <td>{formatScore(row.citation_precision)}</td>
                    <td>{formatScore(row.citation_recall)}</td>
                    <td>{formatScore(row.abstention_rate)}</td>
                    <td>
                      {row.mean_cost_per_task_usd === null
                        ? "unknown"
                        : `$${row.mean_cost_per_task_usd.toFixed(4)}`}
                    </td>
                    <td>
                      {row.latency_p95_ms === null
                        ? "—"
                        : `${Math.round(row.latency_p95_ms)} ms`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {Object.keys(byType).length > 0 ? (
            <table className="data mt-1.5" aria-label="Citation accuracy by query type">
              <thead>
                <tr>
                  <th>Query type</th>
                  <th>Cases</th>
                  <th>Retrieval recall</th>
                  <th>Mean citation accuracy</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(byType).map(([type, row]) => (
                  <tr key={type}>
                    <td>{type}</td>
                    <td>{row.case_count}</td>
                    <td>{formatScore(row.retrieval_recall)}</td>
                    <td>{formatScore(row.mean_citation_accuracy)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {ruleRows.length > 0 ? (
            <table className="data mt-1.5" aria-label="Per-rule precision and recall">
              <thead>
                <tr>
                  <th>Rule</th>
                  <th>Precision</th>
                  <th>Recall</th>
                </tr>
              </thead>
              <tbody>
                {ruleRows.map((row) => (
                  <tr key={row.rule}>
                    <td>
                      {row.rule}
                      {row.definitional ? (
                        <span className="muted"> (definitional — scored by definition, not detection)</span>
                      ) : null}
                    </td>
                    <td>{formatScore(row.precision)}</td>
                    <td>{formatScore(row.recall)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {benford ? <p className="muted mt-1.5">{benford}</p> : null}
        </>
      ) : null}
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <label className="text-[13px]">
          <span className="muted block">Run under model (empty = configured primary)</span>
          <select
            className="field mt-1"
            value={overrideModel}
            onChange={(e) => setOverrideModel(e.target.value)}
          >
            <option value="">Configured primary</option>
            {aliases.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
        <label className="text-[13px]">
          <span className="muted block">Mode</span>
          <select
            className="field mt-1"
            value={evalMode}
            onChange={(e) => setEvalMode(e.target.value)}
          >
            <option value="champion">Champion — publishes the numbers</option>
            <option value="shadow">Shadow — logged, not shown</option>
            <option value="canary">Canary — challenger under test</option>
          </select>
        </label>
        <button className="btn btn-primary" onClick={rerun} disabled={running}>
          {running ? "Running…" : "Re-run standing evaluation"}
        </button>
        {runError ? <span className="text-[13px] text-risk-critical">{runError}</span> : null}
      </div>
      <p className="muted mt-1.5">
        A shadow or canary run under a challenger never changes the published numbers — only
        a champion run under the configured primary clears the eval-pending flag.
      </p>
    </>
  );
}

/**
 * Rule catalog — each rule's definition, threshold, population, and expected false-positive rate,
 * merged with its measured precision/recall on the labelled sample data. A rule that is not
 * measurable on the sample shows a dash, never 0.00; Benford is a population-level observation,
 * never scored as precision/recall.
 */
function RuleCatalogSection({ engagementId }: { engagementId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["rule-catalog", engagementId],
    queryFn: () => bffGet<RuleCatalog>(`/api/bff/engagements/${engagementId}/risk/rules`),
  });

  return (
    <>
      <h3 className="mt-6">Rule performance</h3>
      <p className="muted mt-1.5">
        Every detection rule, with what it checks, the threshold it fires on, and how it
        actually performed on the labelled sample data — measured, not asserted.
      </p>
      {isLoading ? <p className="muted mt-1.5">Loading rule catalog…</p> : null}
      {error ? (
        <div className="mt-1.5">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data ? (
        <>
          <p className="muted mt-1.5">
            {data.transaction_count} transactions in this engagement ·{" "}
            {data.labels_available
              ? "scored against the labelled sample set"
              : "no labels for this engagement — precision/recall are not measured here"}{" "}
            ·{" "}
            {data.roster_available ? "employee roster available" : "no employee roster"}
          </p>
          <table className="data mt-1.5" aria-label="Rule catalog with measured precision and recall">
            <thead>
              <tr>
                <th>Rule</th>
                <th>Definition</th>
                <th>Threshold</th>
                <th>Population</th>
                <th>Expected FP rate</th>
                <th>Precision</th>
                <th>Recall</th>
              </tr>
            </thead>
            <tbody>
              {data.rules.map((rule) => (
                <tr key={rule.rule}>
                  <td>
                    {rule.name}
                    {rule.reliability_note ? (
                      <div className="muted text-xs">{rule.reliability_note}</div>
                    ) : null}
                  </td>
                  <td>{rule.definition}</td>
                  <td className="mono text-xs">{rule.threshold}</td>
                  <td>{rule.population}</td>
                  <td>{rule.expected_false_positive_rate}</td>
                  <td>
                    {rule.measured_precision === null ? (
                      <span className="muted">— not measurable</span>
                    ) : (
                      rule.measured_precision.toFixed(2)
                    )}
                  </td>
                  <td>
                    {rule.measured_recall === null ? (
                      <span className="muted">— not measurable</span>
                    ) : (
                      rule.measured_recall.toFixed(2)
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted mt-1.5">
            Benford deviation: {data.benford.fired ? "fired" : "did not fire"}
            {data.benford.mad !== null ? ` (MAD ${data.benford.mad.toFixed(4)})` : ""} · n=
            {data.benford.sample_size} · {data.benford.reliability}
          </p>
        </>
      ) : null}
    </>
  );
}

/**
 * Per-engagement AI settings — model choice, retrieval depth, guardrail strictness,
 * temperature and the daily spend limit. Saved per engagement; any actual change marks the
 * standing evaluation as pending a re-run, and the re-run result shows in the section above.
 */
function AiSettingsSection({ engagementId }: { engagementId: string }) {
  const queryClient = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["ai-config", engagementId],
    queryFn: () => bffGet<AiConfig>(`/api/bff/engagements/${engagementId}/ai-config`),
  });
  const [modelPrimary, setModelPrimary] = useState("");
  const [modelFast, setModelFast] = useState("");
  const [modelRag, setModelRag] = useState("");
  const [modelOrchestration, setModelOrchestration] = useState("");
  const [modelClassification, setModelClassification] = useState("");
  const [modelAdjudication, setModelAdjudication] = useState("");
  const [modelReport, setModelReport] = useState("");
  const [clearTaskModels, setClearTaskModels] = useState(false);
  const [residency, setResidency] = useState("standard");
  const [topK, setTopK] = useState(5);
  const [strictness, setStrictness] = useState("standard");
  const [temperature, setTemperature] = useState(0);
  const [budget, setBudget] = useState("");
  const [clearBudget, setClearBudget] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const versionsQuery = useQuery({
    queryKey: ["llm-model-versions"],
    queryFn: () => bffGet<LlmModelVersion[]>("/api/bff/models"),
  });
  const aliases = Array.from(
    new Set((versionsQuery.data ?? []).map((v) => v.alias)),
  ).sort();
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (data && !hydrated) {
      setModelPrimary(data.model_primary);
      setModelFast(data.model_fast);
      setModelRag(data.model_rag ?? "");
      setModelOrchestration(data.model_orchestration ?? "");
      setModelClassification(data.model_classification ?? "");
      setModelAdjudication(data.model_adjudication ?? "");
      setModelReport(data.model_report ?? "");
      setResidency(data.data_residency ?? "standard");
      setTopK(data.top_k);
      setStrictness(data.guardrail_strictness);
      setTemperature(data.temperature);
      setBudget(data.daily_budget_usd === null ? "" : String(data.daily_budget_usd));
      setHydrated(true);
    }
  }, [data, hydrated]);

  async function save() {
    setSaving(true);
    setSaved(false);
    setSaveError(null);
    try {
      const body: Record<string, unknown> = {
        model_primary: modelPrimary,
        model_fast: modelFast,
        top_k: topK,
        guardrail_strictness: strictness,
        temperature,
        data_residency: residency,
      };
      if (clearTaskModels) {
        body.clear_task_models = true;
      } else {
        if (modelRag) body.model_rag = modelRag;
        if (modelOrchestration) body.model_orchestration = modelOrchestration;
        if (modelClassification) body.model_classification = modelClassification;
        if (modelAdjudication) body.model_adjudication = modelAdjudication;
        if (modelReport) body.model_report = modelReport;
      }
      if (clearBudget) body.clear_daily_budget_usd = true;
      else if (budget.trim() !== "") body.daily_budget_usd = Number(budget);
      const updated = await bffPut<AiConfig>(
        `/api/bff/engagements/${engagementId}/ai-config`,
        body,
      );
      setClearBudget(false);
      setClearTaskModels(false);
      setBudget(updated.daily_budget_usd === null ? "" : String(updated.daily_budget_usd));
      setModelRag(updated.model_rag ?? "");
      setModelOrchestration(updated.model_orchestration ?? "");
      setModelClassification(updated.model_classification ?? "");
      setModelAdjudication(updated.model_adjudication ?? "");
      setModelReport(updated.model_report ?? "");
      setResidency(updated.data_residency ?? "standard");
      setSaved(true);
      await queryClient.invalidateQueries({ queryKey: ["ai-config", engagementId] });
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <h3 className="mt-6">AI settings</h3>
      <p className="muted mt-1.5">
        Per-engagement model, retrieval depth, guardrail strictness, temperature and spend
        limit. Changing any setting marks the standing evaluation as pending a re-run — run it
        above to see the result under the new settings.
      </p>
      {isLoading ? <p className="muted mt-1.5">Loading AI settings…</p> : null}
      {error ? (
        <div className="mt-1.5">
          <ErrorNotice error={error} />
        </div>
      ) : null}
      {data && hydrated ? (
        <div className="card mt-3 max-w-[560px]">
          <div className="grid gap-3">
            <label className="text-[13px]">
              <span className="muted block">Primary model (alias)</span>
              <select
                className="field mt-1"
                value={modelPrimary}
                onChange={(e) => setModelPrimary(e.target.value)}
              >
                {aliases.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
                {modelPrimary && !aliases.includes(modelPrimary) ? (
                  <option value={modelPrimary}>{modelPrimary}</option>
                ) : null}
              </select>
            </label>
            <label className="text-[13px]">
              <span className="muted block">Fast model (alias — Ray router)</span>
              <select
                className="field mt-1"
                value={modelFast}
                onChange={(e) => setModelFast(e.target.value)}
              >
                {aliases.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
                {modelFast && !aliases.includes(modelFast) ? (
                  <option value={modelFast}>{modelFast}</option>
                ) : null}
              </select>
            </label>
            <div className="grid gap-3">
              <p className="muted">
                Per-task models — empty means the task&apos;s default (RAG, orchestration and
                report follow the primary; classification follows the fast model;
                adjudication uses the escalation alias). Aliases come from the LLM registry.
              </p>
              {(
                [
                  {
                    key: "model_rag",
                    label: "RAG drafting",
                    value: modelRag,
                    set: setModelRag,
                    fallback: modelPrimary,
                  },
                  {
                    key: "model_orchestration",
                    label: "Investigation orchestration",
                    value: modelOrchestration,
                    set: setModelOrchestration,
                    fallback: modelPrimary,
                  },
                  {
                    key: "model_classification",
                    label: "Classification / extraction",
                    value: modelClassification,
                    set: setModelClassification,
                    fallback: modelFast,
                  },
                  {
                    key: "model_adjudication",
                    label: "Adjudication",
                    value: modelAdjudication,
                    set: setModelAdjudication,
                    fallback: "audit-escalation",
                  },
                  {
                    key: "model_report",
                    label: "Report writing",
                    value: modelReport,
                    set: setModelReport,
                    fallback: modelPrimary,
                  },
                ] as {
                  key: string;
                  label: string;
                  value: string;
                  set: (value: string) => void;
                  fallback: string;
                }[]
              ).map(({ key, label, value, set, fallback }) => (
                <label key={key} className="text-[13px]">
                  <span className="muted block">
                    {label} (default: {fallback})
                  </span>
                  <select
                    className="field mt-1"
                    value={value}
                    onChange={(e) => set(e.target.value)}
                  >
                    <option value="">Default ({fallback})</option>
                    {aliases.map((a) => (
                      <option key={a} value={a}>
                        {a}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
              <label className="flex items-center gap-2 text-[13px]">
                <input
                  type="checkbox"
                  checked={clearTaskModels}
                  onChange={(e) => setClearTaskModels(e.target.checked)}
                />
                Reset all per-task models to their defaults
              </label>
            </div>
            <label className="text-[13px]">
              <span className="muted block">Data residency</span>
              <select
                className="field mt-1"
                value={residency}
                onChange={(e) => setResidency(e.target.value)}
              >
                <option value="standard">
                  Standard — global routing (direct Claude API is US/global; OpenAI API is
                  AU storage, not AU processing)
                </option>
                <option value="au-only">
                  AU-only — Bedrock au. route; never falls back across the boundary
                </option>
              </select>
            </label>
            <div className="flex gap-4">
              <label className="text-[13px]">
                <span className="muted block">Retrieval depth (top-K, 1–20)</span>
                <input
                  className="field mt-1"
                  type="number"
                  min={1}
                  max={20}
                  value={topK}
                  onChange={(e) => setTopK(Number(e.target.value))}
                />
              </label>
              <label className="text-[13px]">
                <span className="muted block">Temperature (0–2)</span>
                <input
                  className="field mt-1"
                  type="number"
                  min={0}
                  max={2}
                  step={0.1}
                  value={temperature}
                  onChange={(e) => setTemperature(Number(e.target.value))}
                />
              </label>
            </div>
            <label className="text-[13px]">
              <span className="muted block">Guardrail strictness</span>
              <select
                className="field mt-1"
                value={strictness}
                onChange={(e) => setStrictness(e.target.value)}
              >
                <option value="standard">Standard — PII redacted</option>
                <option value="strict">Strict — PII blocks the call</option>
              </select>
            </label>
            <label className="text-[13px]">
              <span className="muted block">Daily AI spend limit (USD, empty = no limit)</span>
              <input
                className="field mt-1"
                type="number"
                min={0}
                step={0.01}
                value={budget}
                disabled={clearBudget}
                onChange={(e) => setBudget(e.target.value)}
              />
            </label>
            <label className="flex items-center gap-2 text-[13px]">
              <input
                type="checkbox"
                checked={clearBudget}
                onChange={(e) => setClearBudget(e.target.checked)}
              />
              Remove the spend limit
            </label>
          </div>
          <div className="mt-4 flex items-center gap-3">
            <button className="btn btn-primary" onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save AI settings"}
            </button>
            {saved ? (
              <span className="text-[13px]">
                Saved.
                {data.eval_pending
                  ? " Standing evaluation is pending a re-run."
                  : ""}
              </span>
            ) : null}
            {saveError ? (
              <span className="text-[13px] text-risk-critical">{saveError}</span>
            ) : null}
          </div>
        </div>
      ) : null}
    </>
  );
}

function Metric({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <div className="text-3xl font-bold">{value}</div>
      <div className="muted mt-0.5">{label}</div>
    </div>
  );
}
