"use client";

/**
 * Models section — prompts, evals, and the fraud-ensemble registry (Phase 4).
 *
 * * Prompts — versioned system prompts per agent role (agent-orchestrator):
 *   list, create a draft, promote, roll back. A draft becomes live only via
 *   promote; the graph resolves its prompts from the active version.
 * * Evals — run the deterministic citation-hygiene eval over supplied cases,
 *   list past runs, inspect one run, and test the guardrail scanners on a
 *   piece of text (injection / PII, no model call, no persistence).
 * * Model registry — the fraud-ensemble versions (apps/api risk): register a
 *   version with four combiner weights, promote it (the next risk-score run
 *   stamps its version and weights on every score), archive it, plus the
 *   cross-validation/ablation report, score-drift (PSI), and calibration
 *   (score deciles vs human-confirmed true-positive rate).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { barsFor } from "@/lib/charts";
import { bffGet, bffPost } from "@/lib/client-api";
import type {
  EvalRun,
  ExperimentRun,
  GuardrailTestResult,
  ModelCalibration,
  ModelDrift,
  ModelEndpoint,
  ModelValidationResult,
  ModelVersion,
  PromptVersion,
  RiskScore,
  RiskScoreExplanation,
} from "@/lib/types";
import { LlmRegistryPanel } from "@/components/LlmRegistryPanel";
import { ErrorNotice, SkeletonCards } from "@/components/ui";
import { useToast } from "@/components/Toast";

const AGENT_ROLES = [
  "planner",
  "retrieval",
  "sql",
  "knowledge_graph",
  "fraud_detection",
  "report_generation",
  "context_engineering",
  "evaluation",
  "guardrail",
  "ray_actions",
] as const;

const SIGNALS = [
  "rule_engine",
  "isolation_forest",
  "hdbscan_cohort",
  "graph_centrality",
] as const;

type ModelsTab =
  | "prompts"
  | "evals"
  | "registry"
  | "llm-registry"
  | "experiments"
  | "serving"
  | "playground";

const TABS: { key: ModelsTab; label: string }[] = [
  { key: "prompts", label: "Prompts" },
  { key: "evals", label: "Evals" },
  { key: "registry", label: "Model registry" },
  { key: "llm-registry", label: "LLM registry" },
  { key: "experiments", label: "Experiments" },
  { key: "serving", label: "Serving" },
  { key: "playground", label: "Playground" },
];

export function ModelsPanel({ engagementId }: { engagementId: string }) {
  const [tab, setTab] = useState<ModelsTab>("prompts");
  return (
    <div className="panel-stack">
      <div role="tablist" aria-label="Models surfaces">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "prompts" && <PromptsTab engagementId={engagementId} />}
      {tab === "evals" && <EvalsTab engagementId={engagementId} />}
      {tab === "registry" && <RegistryTab engagementId={engagementId} />}
      {tab === "llm-registry" && <LlmRegistryPanel />}
      {tab === "experiments" && <ExperimentsTab engagementId={engagementId} />}
      {tab === "serving" && <ServingTab engagementId={engagementId} />}
      {tab === "playground" && <PlaygroundTab engagementId={engagementId} />}
    </div>
  );
}

/* ------------------------------------------------------------------ prompts */

function PromptsTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [roleFilter, setRoleFilter] = useState("");
  const [role, setRole] = useState<string>("planner");
  const [content, setContent] = useState("");
  const [modelAlias, setModelAlias] = useState("");

  const versionsQuery = useQuery({
    queryKey: ["prompt-versions", engagementId, roleFilter],
    queryFn: () =>
      bffGet<PromptVersion[]>(
        `/api/bff/engagements/${engagementId}/prompts${roleFilter ? `?role=${roleFilter}` : ""}`,
      ),
  });

  const create = useMutation({
    mutationFn: (body: { role: string; content: string; model_alias?: string }) =>
      bffPost<PromptVersion>(`/api/bff/engagements/${engagementId}/prompts`, body),
    onSuccess: () => {
      setContent("");
      toast.show("Draft prompt version created.");
      void queryClient.invalidateQueries({
        queryKey: ["prompt-versions", engagementId],
      });
    },
  });
  const promote = useMutation({
    mutationFn: (id: string) =>
      bffPost<PromptVersion>(
        `/api/bff/engagements/${engagementId}/prompts/${id}/promote`,
        {},
      ),
    onSuccess: () => {
      toast.show("Prompt version promoted.");
      void queryClient.invalidateQueries({
        queryKey: ["prompt-versions", engagementId],
      });
    },
  });
  const rollback = useMutation({
    mutationFn: (id: string) =>
      bffPost<PromptVersion>(
        `/api/bff/engagements/${engagementId}/prompts/${id}/rollback`,
        {},
      ),
    onSuccess: () => {
      toast.show("Prompt version rolled back.");
      void queryClient.invalidateQueries({
        queryKey: ["prompt-versions", engagementId],
      });
    },
  });

  return (
    <div className="panel-stack">
      <p className="muted">
        Prompt versions are global by role — the engagement scopes this page,
        not the data. A draft becomes live only when promoted.
      </p>
      <label>
        Filter by role
        <select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
          <option value="">All roles</option>
          {AGENT_ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      </label>
      {versionsQuery.isPending && <SkeletonCards />}
      {versionsQuery.isError && <ErrorNotice error={versionsQuery.error} />}
      {versionsQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Role</th>
              <th>Version</th>
              <th>Status</th>
              <th>Model</th>
              <th>Created</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {versionsQuery.data.map((v) => (
              <tr key={v.id}>
                <td>{v.role}</td>
                <td>v{v.version}</td>
                <td>{v.status}</td>
                <td>{v.model_alias}</td>
                <td>{v.created_at ?? "—"}</td>
                <td>
                  {v.status === "draft" && (
                    <button
                      type="button"
                      disabled={promote.isPending}
                      onClick={() => promote.mutate(v.id)}
                    >
                      Promote
                    </button>
                  )}{" "}
                  {v.status === "active" && (
                    <button
                      type="button"
                      disabled={rollback.isPending}
                      onClick={() => rollback.mutate(v.id)}
                    >
                      Roll back
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {versionsQuery.data.length === 0 && (
              <tr>
                <td colSpan={6}>No stored prompt versions yet — the graph uses its in-memory defaults.</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate({
            role,
            content,
            ...(modelAlias.trim() ? { model_alias: modelAlias.trim() } : {}),
          });
        }}
      >
        <h3>Create a draft prompt version</h3>
        <label>
          Role
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            {AGENT_ROLES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </label>
        <label>
          Model alias (optional)
          <input
            value={modelAlias}
            onChange={(e) => setModelAlias(e.target.value)}
            placeholder="gpt-4o"
          />
        </label>
        <label>
          System prompt
          <textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            rows={6}
            required
            aria-label="System prompt content"
          />
        </label>
        <div>
          <button type="submit" disabled={create.isPending || !content.trim()}>
            {create.isPending ? "Creating…" : "Create draft"}
          </button>
        </div>
        {create.isError && <ErrorNotice error={create.error} />}
        {(promote.isError || rollback.isError) && (
          <ErrorNotice error={promote.isError ? promote.error : rollback.error} />
        )}
      </form>
    </div>
  );
}

/* -------------------------------------------------------------------- evals */

const EXAMPLE_CASES = JSON.stringify(
  {
    cases: [
      {
        answer: "The duplicate payment was $5,000 [chunk:abc123].",
        passages: [{ chunk_id: "abc123", text: "A duplicate payment of $5,000 was found." }],
      },
    ],
  },
  null,
  2,
);

function EvalsTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [casesJson, setCasesJson] = useState(EXAMPLE_CASES);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [guardrailText, setGuardrailText] = useState("");
  const [guardrailResult, setGuardrailResult] = useState<GuardrailTestResult | null>(null);

  const runsQuery = useQuery({
    queryKey: ["eval-runs", engagementId],
    queryFn: () =>
      bffGet<EvalRun[]>(`/api/bff/engagements/${engagementId}/evals/runs`),
  });
  const runDetailQuery = useQuery({
    queryKey: ["eval-run", engagementId, selectedRunId],
    queryFn: () =>
      bffGet<EvalRun>(`/api/bff/engagements/${engagementId}/evals/runs/${selectedRunId}`),
    enabled: selectedRunId !== null,
  });

  const runEval = useMutation({
    mutationFn: (body: unknown) =>
      bffPost<EvalRun>(`/api/bff/engagements/${engagementId}/evals/run`, body),
    onSuccess: (run) => {
      toast.show("Eval run finished.");
      setSelectedRunId(run.id);
      void queryClient.invalidateQueries({ queryKey: ["eval-runs", engagementId] });
    },
  });
  const testGuardrails = useMutation({
    mutationFn: (text: string) =>
      bffPost<GuardrailTestResult>(
        `/api/bff/engagements/${engagementId}/guardrails/test`,
        { text },
      ),
    onSuccess: (result) => setGuardrailResult(result),
  });

  const runEvalFromText = () => {
    try {
      runEval.mutate(JSON.parse(casesJson) as unknown);
    } catch {
      // Invalid JSON is a user error — the button does nothing rather than
      // sending a body the API would reject.
    }
  };

  return (
    <div className="panel-stack">
      <h3>Run citation-hygiene eval</h3>
      <p className="muted">
        Deterministic evals over supplied cases: coverage of cited passages,
        unknown citations, and (when a judge model is configured) an LLM-as-judge
        score. The run is persisted.
      </p>
      <label>
        Cases (JSON)
        <textarea
          value={casesJson}
          onChange={(e) => setCasesJson(e.target.value)}
          rows={8}
          aria-label="Eval cases JSON"
        />
      </label>
      <div>
        <button type="button" disabled={runEval.isPending} onClick={runEvalFromText}>
          {runEval.isPending ? "Running…" : "Run eval"}
        </button>
      </div>
      {runEval.isError && <ErrorNotice error={runEval.error} />}

      <h3>Past eval runs</h3>
      {runsQuery.isPending && <SkeletonCards />}
      {runsQuery.isError && <ErrorNotice error={runsQuery.error} />}
      {runsQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Created</th>
              <th>Cases</th>
              <th>Passed</th>
              <th>Judge</th>
              <th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {runsQuery.data.map((run) => (
              <tr key={run.id}>
                <td>{run.created_at ?? "—"}</td>
                <td>{run.case_count}</td>
                <td>
                  {run.pass_count}/{run.case_count}
                </td>
                <td>{run.judge_available ? "available" : "unavailable"}</td>
                <td>
                  <button type="button" onClick={() => setSelectedRunId(run.id)}>
                    View
                  </button>
                </td>
              </tr>
            ))}
            {runsQuery.data.length === 0 && (
              <tr>
                <td colSpan={5}>No eval runs yet.</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      {runDetailQuery.data !== undefined && (
        <div className="panel-stack">
          <h3>Run detail</h3>
          <ul>
            {runDetailQuery.data.results.map((result) => (
              <li key={result.case_index}>
                Case {result.case_index + 1}: {result.passed ? "passed" : "failed"} — coverage{" "}
                {Math.round(result.coverage * 100)}%
                {result.unknown_citations.length > 0 &&
                  ` — unknown citations: ${result.unknown_citations.join(", ")}`}
                {result.judge_score !== null && ` — judge ${result.judge_score}`}
              </li>
            ))}
          </ul>
        </div>
      )}

      <h3>Test guardrails</h3>
      <p className="muted">
        The same deterministic injection / PII scanners the graph uses — no model
        call, nothing persisted. PII is reported and redacted, never a block.
      </p>
      <label>
        Text to scan
        <textarea
          value={guardrailText}
          onChange={(e) => setGuardrailText(e.target.value)}
          rows={3}
          aria-label="Text to scan with guardrails"
        />
      </label>
      <div>
        <button
          type="button"
          disabled={testGuardrails.isPending || !guardrailText.trim()}
          onClick={() => testGuardrails.mutate(guardrailText)}
        >
          {testGuardrails.isPending ? "Scanning…" : "Scan text"}
        </button>
      </div>
      {testGuardrails.isError && <ErrorNotice error={testGuardrails.error} />}
      {guardrailResult !== null && (
        <div className="panel-stack">
          <p>
            {guardrailResult.blocked ? "Blocked: an injection pattern hit." : "Not blocked."}
          </p>
          <p className="muted">Redacted: {guardrailResult.redacted_text}</p>
          {guardrailResult.pii_hits.length > 0 && (
            <p>PII hits: {guardrailResult.pii_hits.length}</p>
          )}
        </div>
      )}
    </div>
  );
}

/* --------------------------------------------------------- model registry */

function RegistryTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [version, setVersion] = useState("");
  const [weights, setWeights] = useState<Record<string, string>>({
    rule_engine: "0.40",
    isolation_forest: "0.30",
    hdbscan_cohort: "0.15",
    graph_centrality: "0.15",
  });
  const [notes, setNotes] = useState("");

  const versionsQuery = useQuery({
    queryKey: ["model-versions", engagementId],
    queryFn: () =>
      bffGet<ModelVersion[]>(`/api/bff/engagements/${engagementId}/risk/model-versions`),
  });
  const validationQuery = useQuery({
    queryKey: ["model-validation", engagementId],
    queryFn: () =>
      bffGet<ModelValidationResult>(
        `/api/bff/engagements/${engagementId}/risk/model-validation`,
      ),
  });
  const driftQuery = useQuery({
    queryKey: ["model-drift", engagementId],
    queryFn: () =>
      bffGet<ModelDrift>(`/api/bff/engagements/${engagementId}/risk/model-drift`),
  });
  const calibrationQuery = useQuery({
    queryKey: ["model-calibration", engagementId],
    queryFn: () =>
      bffGet<ModelCalibration>(
        `/api/bff/engagements/${engagementId}/risk/model-calibration`,
      ),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["model-versions", engagementId] });
  const create = useMutation({
    mutationFn: (body: { version: string; weights: Record<string, number>; notes?: string }) =>
      bffPost<ModelVersion>(
        `/api/bff/engagements/${engagementId}/risk/model-versions`,
        body,
      ),
    onSuccess: () => {
      setVersion("");
      toast.show("Model version registered.");
      invalidate();
    },
  });
  const promote = useMutation({
    mutationFn: (id: string) =>
      bffPost<ModelVersion>(
        `/api/bff/engagements/${engagementId}/risk/model-versions/${id}/promote`,
        {},
      ),
    onSuccess: () => {
      toast.show("Model version promoted — the next risk-score run uses it.");
      invalidate();
    },
  });
  const archive = useMutation({
    mutationFn: (id: string) =>
      bffPost<ModelVersion>(
        `/api/bff/engagements/${engagementId}/risk/model-versions/${id}/archive`,
        {},
      ),
    onSuccess: () => {
      toast.show("Model version archived.");
      invalidate();
    },
  });

  const parsedWeights: Record<string, number> = {};
  for (const signal of SIGNALS) {
    const value = Number.parseFloat(weights[signal] ?? "");
    if (!Number.isNaN(value)) parsedWeights[signal] = value;
  }

  return (
    <div className="panel-stack">
      <p className="muted">
        The registry holds the fraud ensemble&apos;s versions. Promoting a
        version makes it the scoring version: the next risk-score run stamps
        its version string and weights on every score. Archived versions stay
        in the registry — which weights produced which scores must stay
        auditable.
      </p>
      {versionsQuery.isPending && <SkeletonCards />}
      {versionsQuery.isError && <ErrorNotice error={versionsQuery.error} />}
      {versionsQuery.data !== undefined && (
        <table className="data">
          <thead>
            <tr>
              <th>Version</th>
              <th>Weights</th>
              <th>Status</th>
              <th>Created</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {versionsQuery.data.map((v) => (
              <tr key={v.id}>
                <td>{v.version}</td>
                <td>
                  {SIGNALS.map((s) => `${s} ${v.weights[s] ?? "—"}`).join(" · ")}
                </td>
                <td>
                  {v.is_active ? "active" : v.is_archived ? "archived" : "inactive"}
                </td>
                <td>{v.created_at}</td>
                <td>
                  {!v.is_active && !v.is_archived && (
                    <button
                      type="button"
                      disabled={promote.isPending}
                      onClick={() => promote.mutate(v.id)}
                    >
                      Promote
                    </button>
                  )}{" "}
                  {!v.is_active && !v.is_archived && (
                    <button
                      type="button"
                      disabled={archive.isPending}
                      onClick={() => archive.mutate(v.id)}
                    >
                      Archive
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate({
            version: version.trim(),
            weights: parsedWeights,
            ...(notes.trim() ? { notes: notes.trim() } : {}),
          });
        }}
      >
        <h3>Register a new version</h3>
        <label>
          Version
          <input
            value={version}
            onChange={(e) => setVersion(e.target.value)}
            placeholder="v2"
            required
          />
        </label>
        {SIGNALS.map((signal) => (
          <label key={signal}>
            {signal} weight (0–1)
            <input
              type="number"
              step="0.01"
              min="0"
              max="1"
              value={weights[signal] ?? ""}
              onChange={(e) =>
                setWeights((prev) => ({ ...prev, [signal]: e.target.value }))
              }
              required
            />
          </label>
        ))}
        <label>
          Notes (optional)
          <input value={notes} onChange={(e) => setNotes(e.target.value)} />
        </label>
        <div>
          <button type="submit" disabled={create.isPending || !version.trim()}>
            {create.isPending ? "Registering…" : "Register version"}
          </button>
        </div>
        {(create.isError || promote.isError || archive.isError) && (
          <ErrorNotice
            error={
              create.isError ? create.error : promote.isError ? promote.error : archive.error
            }
          />
        )}
      </form>

      <h3>Cross-validation &amp; ablation</h3>
      {validationQuery.isPending && <SkeletonCards />}
      {validationQuery.isError && <ErrorNotice error={validationQuery.error} />}
      {validationQuery.data !== undefined && (
        <div className="panel-stack">
          <p>
            {validationQuery.data.transaction_count} transactions,{" "}
            {validationQuery.data.flagged_count} flagged. Baseline combined AUC:{" "}
            {validationQuery.data.baseline_combined_auc ?? "not computable yet"}.
          </p>
          {validationQuery.data.isolation_forest !== null && (
            <p>
              Isolation Forest {validationQuery.data.isolation_forest.fold_count}-fold
              ROC AUC {validationQuery.data.isolation_forest.roc_auc_mean}
              {validationQuery.data.isolation_forest.roc_auc_std !== null &&
                ` ± ${validationQuery.data.isolation_forest.roc_auc_std}`}
              ; precision@P90 {validationQuery.data.isolation_forest.precision_at_p90_mean},
              recall@P90 {validationQuery.data.isolation_forest.recall_at_p90_mean}.
            </p>
          )}
          {validationQuery.data.combiner_ablation.length > 0 && (
            <table className="data">
              <thead>
                <tr>
                  <th>Signal removed</th>
                  <th>AUC without it</th>
                  <th>Delta</th>
                </tr>
              </thead>
              <tbody>
                {validationQuery.data.combiner_ablation.map((entry) => (
                  <tr key={entry.signal_name}>
                    <td>{entry.signal_name}</td>
                    <td>{entry.auc_without_signal ?? "—"}</td>
                    <td>{entry.delta ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      <h3>Score drift (PSI)</h3>
      {driftQuery.isPending && <SkeletonCards />}
      {driftQuery.isError && <ErrorNotice error={driftQuery.error} />}
      {driftQuery.data !== undefined &&
        (driftQuery.data.psi === null ? (
          <p className="muted">
            Nothing to compare yet — drift needs scores under two versions.
          </p>
        ) : (
          <div className="panel-stack">
            <p>
              {driftQuery.data.older_version} → {driftQuery.data.newer_version} · PSI{" "}
              {driftQuery.data.psi} · means {driftQuery.data.older_mean} →{" "}
              {driftQuery.data.newer_mean} · n {driftQuery.data.older_count} →{" "}
              {driftQuery.data.newer_count}
            </p>
            <BarChart
              bars={barsFor(
                driftQuery.data.buckets.map((b) => ({
                  label: `${b.bucket} (new ${Math.round(b.actual_share * 100)}% vs old ${Math.round(b.expected_share * 100)}%)`,
                  value: b.psi_contribution,
                })),
              )}
            />
          </div>
        ))}

      <h3>Calibration</h3>
      {calibrationQuery.isPending && <SkeletonCards />}
      {calibrationQuery.isError && <ErrorNotice error={calibrationQuery.error} />}
      {calibrationQuery.data !== undefined &&
        (calibrationQuery.data.buckets.length === 0 ? (
          <p className="muted">No scores yet — calibration needs scored transactions.</p>
        ) : (
          <div className="panel-stack">
            <p className="muted">
              Score deciles vs the human-confirmed true-positive rate among
              flagged transactions in each decile (version{" "}
              {calibrationQuery.data.score_version ?? "—"}). A decile with no
              flagged transactions has no rate — no evidence, not evidence of
              none.
            </p>
            <BarChart
              bars={barsFor(
                calibrationQuery.data.buckets.map((b) => ({
                  label: `${b.bucket}: ${b.confirmed_rate === null ? "no flagged" : `${Math.round(b.confirmed_rate * 100)}% confirmed`} (${b.flagged_count}/${b.transaction_count})`,
                  value: b.confirmed_rate ?? 0,
                })),
              )}
            />
          </div>
        ))}
    </div>
  );
}

/* ------------------------------------------------------------- chart bits */

function BarChart({ bars }: { bars: { label: string; value: number; fraction: number }[] }) {
  return (
    <div className="panel-stack" role="img" aria-label="Bar chart">
      {bars.map((bar) => (
        <div key={bar.label}>
          <span>{bar.label}</span>
          <div
            aria-hidden="true"
            style={{
              height: 8,
              width: `${Math.max(1, bar.fraction * 100)}%`,
              background: "rgb(var(--brand))",
              borderRadius: 4,
            }}
          />
        </div>
      ))}
    </div>
  );
}

/* ---------------------------------------------------------- experiments */

function ExperimentsTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [modelName, setModelName] = useState("fraud-ensemble");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const experimentsQuery = useQuery({
    queryKey: ["experiments", engagementId],
    queryFn: () =>
      bffGet<ExperimentRun[]>(`/api/bff/engagements/${engagementId}/risk/experiments`),
  });
  const selectedQuery = useQuery({
    queryKey: ["experiment", engagementId, selectedId],
    queryFn: () =>
      bffGet<ExperimentRun>(
        `/api/bff/engagements/${engagementId}/risk/experiments/${selectedId}`,
      ),
    enabled: selectedId !== null,
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["experiments", engagementId] });
  const create = useMutation({
    mutationFn: () =>
      bffPost<ExperimentRun>(`/api/bff/engagements/${engagementId}/risk/experiments`, {
        name: name.trim(),
        model_name: modelName.trim(),
        params: {},
        metrics: {},
      }),
    onSuccess: (run) => {
      setName("");
      setSelectedId(run.id);
      toast.show("Experiment run started.");
      invalidate();
    },
  });
  const complete = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "completed" | "failed" }) =>
      bffPost<ExperimentRun>(
        `/api/bff/engagements/${engagementId}/risk/experiments/${id}/complete`,
        { status },
      ),
    onSuccess: () => {
      toast.show("Experiment run finished.");
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ["experiment", engagementId, selectedId] });
    },
  });
  // Log one metric to the selected run while it is still running — the
  // backend merges it into the run's metrics (append-only; logging to a
  // completed run is rejected). The value must parse as a number: the
  // backend validates that metrics are numeric.
  const [metricKey, setMetricKey] = useState("");
  const [metricValue, setMetricValue] = useState("");
  const logMetric = useMutation({
    mutationFn: ({ id, key, value }: { id: string; key: string; value: number }) =>
      bffPost<ExperimentRun>(
        `/api/bff/engagements/${engagementId}/risk/experiments/${id}/metrics`,
        { params: {}, metrics: { [key]: value } },
      ),
    onSuccess: () => {
      setMetricKey("");
      setMetricValue("");
      toast.show("Metric logged.");
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ["experiment", engagementId, selectedId] });
    },
  });

  const runs = experimentsQuery.data ?? [];
  const selected = selectedQuery.data ?? runs.find((r) => r.id === selectedId) ?? null;

  return (
    <div className="panel-stack">
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <h3>Start an experiment run</h3>
        <p className="muted">
          MLflow-style runs stored in the database with params and metrics; logging after a
          run completes is rejected, so results are append-only history.
        </p>
        <label>
          Run name
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="if-tuning-v3" required />
        </label>
        <label>
          Model name
          <input value={modelName} onChange={(e) => setModelName(e.target.value)} required />
        </label>
        <button type="submit" disabled={create.isPending}>
          {create.isPending ? "Starting…" : "Start run"}
        </button>
      </form>

      {experimentsQuery.isPending ? (
        <SkeletonCards count={1} />
      ) : experimentsQuery.isError ? (
        <ErrorNotice error={experimentsQuery.error} />
      ) : runs.length === 0 ? (
        <p className="muted">No experiment runs yet.</p>
      ) : (
        <table className="data" aria-label="Experiment runs">
          <thead>
            <tr>
              <th>Run</th>
              <th>Model</th>
              <th>Status</th>
              <th>Metrics</th>
              <th>Created</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr
                key={run.id}
                className={selected?.id === run.id ? "row-selected" : undefined}
                onClick={() => setSelectedId(run.id)}
              >
                <td>{run.name}</td>
                <td>{run.model_name}</td>
                <td>
                  <span className={`status-${run.status}`}>{run.status}</span>
                </td>
                <td className="mono text-xs">
                  {Object.entries(run.metrics)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(", ") || "—"}
                </td>
                <td className="text-xs">{new Date(run.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}</td>
                <td>
                  {run.status === "running" && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        complete.mutate({ id: run.id, status: "completed" });
                      }}
                    >
                      Complete
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selected ? (
        <section>
          <h3>Run detail — {selected.name}</h3>
          <p className="muted text-[13px]">
            Params:{" "}
            <code className="mono text-xs">
              {Object.entries(selected.params).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ") || "—"}
            </code>
          </p>
          {selected.status === "running" ? (
            <form
              className="panel-stack mt-4"
              onSubmit={(e) => {
                e.preventDefault();
                const value = Number(metricValue);
                if (!metricKey.trim() || metricValue.trim() === "" || Number.isNaN(value)) return;
                logMetric.mutate({ id: selected.id, key: metricKey.trim(), value });
              }}
            >
              <h4>Log a metric</h4>
              <p className="muted">
                Metrics merge into the running run; logging after it completes is rejected.
              </p>
              <label>
                Metric name
                <input
                  value={metricKey}
                  onChange={(e) => setMetricKey(e.target.value)}
                  placeholder="precision"
                  required
                />
              </label>
              <label>
                Value
                <input
                  value={metricValue}
                  onChange={(e) => setMetricValue(e.target.value)}
                  placeholder="0.92"
                  inputMode="decimal"
                  required
                />
              </label>
              <button type="submit" disabled={logMetric.isPending}>
                {logMetric.isPending ? "Logging…" : "Log metric"}
              </button>
              {logMetric.isError ? <ErrorNotice error={logMetric.error} /> : null}
            </form>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------- serving */

function ServingTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [versionId, setVersionId] = useState("");
  const [url, setUrl] = useState("");

  const endpointsQuery = useQuery({
    queryKey: ["serving-endpoints", engagementId],
    queryFn: () =>
      bffGet<ModelEndpoint[]>(`/api/bff/engagements/${engagementId}/risk/serving-endpoints`),
  });
  const versionsQuery = useQuery({
    queryKey: ["model-versions", engagementId],
    queryFn: () =>
      bffGet<ModelVersion[]>(`/api/bff/engagements/${engagementId}/risk/model-versions`),
  });

  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["serving-endpoints", engagementId] });
  const create = useMutation({
    mutationFn: () =>
      bffPost<ModelEndpoint>(
        `/api/bff/engagements/${engagementId}/risk/serving-endpoints`,
        { name: name.trim(), model_version_id: versionId },
      ),
    onSuccess: () => {
      setName("");
      toast.show("Serving endpoint created (status: creating).");
      invalidate();
    },
  });
  const setStatus = useMutation({
    mutationFn: ({ id, status, endpointUrl }: { id: string; status: string; endpointUrl?: string }) =>
      bffPost<ModelEndpoint>(
        `/api/bff/engagements/${engagementId}/risk/serving-endpoints/${id}/status`,
        { status, url: endpointUrl },
      ),
    onSuccess: (endpoint) => {
      toast.show(`Endpoint ${endpoint.name} is now ${endpoint.status}.`);
      invalidate();
    },
  });

  const endpoints = endpointsQuery.data ?? [];
  const versions = versionsQuery.data ?? [];

  return (
    <div className="panel-stack">
      <form
        className="panel-stack"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <h3>Create a serving endpoint</h3>
        <p className="muted">
          An endpoint serves one registry version. Going active requires a deployment URL;
          archived versions cannot be served; an active endpoint cannot be deleted.
        </p>
        <label>
          Endpoint name
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="fraud-scoring-prod" required />
        </label>
        <label>
          Model version
          <select value={versionId} onChange={(e) => setVersionId(e.target.value)} required>
            <option value="">Choose a version…</option>
            {versions.map((v) => (
              <option key={v.id} value={v.id}>
                {v.version} — {v.is_archived ? "archived" : v.is_active ? "active" : "inactive"}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={create.isPending || versions.length === 0}>
          {create.isPending ? "Creating…" : "Create endpoint"}
        </button>
      </form>

      {endpointsQuery.isPending ? (
        <SkeletonCards count={1} />
      ) : endpointsQuery.isError ? (
        <ErrorNotice error={endpointsQuery.error} />
      ) : endpoints.length === 0 ? (
        <p className="muted">No serving endpoints yet.</p>
      ) : (
        <table className="data" aria-label="Serving endpoints">
          <thead>
            <tr>
              <th>Endpoint</th>
              <th>Status</th>
              <th>URL</th>
              <th>Created</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {endpoints.map((endpoint) => (
              <tr key={endpoint.id}>
                <td>{endpoint.name}</td>
                <td>
                  <span className={`status-${endpoint.status}`}>{endpoint.status}</span>
                </td>
                <td className="mono text-xs">{endpoint.url ?? "—"}</td>
                <td className="text-xs">{new Date(endpoint.created_at).toLocaleString("en-AU", { dateStyle: "medium", timeStyle: "short" })}</td>
                <td>
                  <div className="flex gap-2">
                    {endpoint.status !== "active" && (
                      <button
                        type="button"
                        onClick={() => {
                          const deploymentUrl = url.trim();
                          if (!deploymentUrl) {
                            toast.show("Enter a deployment URL first — activation requires one.");
                            return;
                          }
                          setStatus.mutate({ id: endpoint.id, status: "active", endpointUrl: deploymentUrl });
                        }}
                      >
                        Activate
                      </button>
                    )}
                    {endpoint.status === "active" && (
                      <button
                        type="button"
                        onClick={() => setStatus.mutate({ id: endpoint.id, status: "inactive" })}
                      >
                        Deactivate
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <label>
        Deployment URL (needed to activate an endpoint)
        <input
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://fraud-scoring.example.internal"
        />
      </label>
    </div>
  );
}

/* ------------------------------------------------------------ playground */

function PlaygroundTab({ engagementId }: { engagementId: string }) {
  const toast = useToast();
  const [ruleSeverity, setRuleSeverity] = useState("high");
  const [isolationForestScore, setIsolationForestScore] = useState(0.8);
  const [hdbscanIsNoise, setHdbscanIsNoise] = useState(true);
  const [vendorTransactionCount, setVendorTransactionCount] = useState(120);
  const [explanation, setExplanation] = useState<RiskScoreExplanation | null>(null);
  const [selectedScoreId, setSelectedScoreId] = useState("");

  const scoresQuery = useQuery({
    queryKey: ["risk-scores", engagementId],
    queryFn: () => bffGet<RiskScore[]>(`/api/bff/engagements/${engagementId}/risk-scores`),
  });

  const score = useMutation({
    mutationFn: () =>
      bffPost<RiskScoreExplanation>(`/api/bff/engagements/${engagementId}/risk/playground`, {
        rule_severity: ruleSeverity,
        isolation_forest_score: isolationForestScore,
        hdbscan_is_noise: hdbscanIsNoise,
        vendor_transaction_count: vendorTransactionCount,
      }),
    onSuccess: (result) => {
      setExplanation(result);
      toast.show("Playground score computed through the real ensemble combiner.");
    },
  });
  const explain = useMutation({
    mutationFn: (scoreId: string) =>
      bffGet<RiskScoreExplanation>(
        `/api/bff/engagements/${engagementId}/risk-scores/${scoreId}/explanation`,
      ),
    onSuccess: (result) => setExplanation(result),
  });

  return (
    <div className="panel-stack">
      <section>
        <h3>What-if score — fraud ensemble playground</h3>
        <p className="muted">
          Scores the signals you supply through the real combiner (rule engine 0.40,
          isolation forest 0.30, HDBSCAN cohort 0.15, graph centrality 0.15). It scores
          signals — it does not run Isolation Forest or HDBSCAN on a transaction.
        </p>
        <form
          className="panel-stack"
          onSubmit={(e) => {
            e.preventDefault();
            score.mutate();
          }}
        >
          <label>
            Rule severity
            <select value={ruleSeverity} onChange={(e) => setRuleSeverity(e.target.value)}>
              <option value="critical">critical</option>
              <option value="high">high</option>
              <option value="medium">medium</option>
              <option value="low">low</option>
            </select>
          </label>
          <label>
            Isolation Forest score (0–1)
            <input
              type="number"
              min={0}
              max={1}
              step={0.01}
              value={isolationForestScore}
              onChange={(e) => setIsolationForestScore(Number(e.target.value))}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={hdbscanIsNoise}
              onChange={(e) => setHdbscanIsNoise(e.target.checked)}
            />{" "}
            HDBSCAN flags this transaction as noise
          </label>
          <label>
            Vendor transaction count
            <input
              type="number"
              min={0}
              value={vendorTransactionCount}
              onChange={(e) => setVendorTransactionCount(Number(e.target.value))}
            />
          </label>
          <button type="submit" disabled={score.isPending}>
            {score.isPending ? "Scoring…" : "Score signals"}
          </button>
        </form>
      </section>

      <section>
        <h3>Explain a stored risk score</h3>
        {scoresQuery.isPending ? (
          <SkeletonCards count={1} />
        ) : scoresQuery.isError ? (
          <ErrorNotice error={scoresQuery.error} />
        ) : (scoresQuery.data ?? []).length === 0 ? (
          <p className="muted">No risk scores yet — run risk scoring first.</p>
        ) : (
          <form
            className="panel-stack"
            onSubmit={(e) => {
              e.preventDefault();
              if (selectedScoreId) explain.mutate(selectedScoreId);
            }}
          >
            <label>
              Risk score
              <select value={selectedScoreId} onChange={(e) => setSelectedScoreId(e.target.value)} required>
                <option value="">Choose a score…</option>
                {(scoresQuery.data ?? []).map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.subject_type} {s.subject_id.slice(0, 8)} — {s.score} ({s.score_version})
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" disabled={explain.isPending || !selectedScoreId}>
              Explain score
            </button>
          </form>
        )}
      </section>

      {explanation ? (
        <section>
          <h3>Explanation — final score {explanation.final_score.toFixed(2)}</h3>
          <p className="muted text-[13px]">{explanation.note}</p>
          <table className="data" aria-label="Score contributions">
            <thead>
              <tr>
                <th>Model</th>
                <th>Signal value</th>
                <th>Weight</th>
                <th>Contribution</th>
              </tr>
            </thead>
            <tbody>
              {explanation.contributions.map((c) => (
                <tr key={c.signal}>
                  <td className="mono text-xs">{c.signal}</td>
                  <td>{c.value}</td>
                  <td>{c.weight.toFixed(2)}</td>
                  <td>{c.weighted_contribution.toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
    </div>
  );
}
