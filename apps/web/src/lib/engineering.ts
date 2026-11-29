/**
 * Helpers — pure functions over the pipeline / data-quality / eval / prompt API shapes
 * (src/lib/types.ts), plus the repo's real model-registry config, labelled as such.
 *
 * The registry values below are NOT live API data and NOT invented: they are copied from the
 * repo's own config files — `services/agent-orchestrator/config/litellm.yaml`
 * (primary-model → openai/gpt-4o, fast-model → openai/gpt-4o-mini), `apps/api/.../retrieval`
 * (BGE-M3, dense vector(1024)) and `apps/api/.../risk/application/combiner.py` (fixed ensemble
 * weights). If those files change, this file must change with them.
 */
import type {
  DataQualityReport,
  EvalRun,
  PipelineRun,
  PromptVersion,
} from "@/lib/types";

/** LiteLLM gateway aliases, from services/agent-orchestrator/config/litellm.yaml. */
export const MODEL_REGISTRY: ReadonlyArray<{
  alias: string;
  model: string;
  use: string;
}> = [
  {
    alias: "primary-model",
    model: "openai/gpt-4o",
    use: "Default alias agent nodes route to (AGENT_DEFAULT_MODEL).",
  },
  {
    alias: "fast-model",
    model: "openai/gpt-4o-mini",
    use: "Lightweight, high-volume calls (e.g. planner decomposition, evaluator groundedness check).",
  },
];

/** LiteLLM router settings from the same file. */
export const LITELLM_ROUTER_SETTINGS = {
  num_retries: 3,
  timeout_seconds: 60,
  allowed_fails: 3,
} as const;

/** Embedding model for the retrieval legs, from apps/api retrieval (BGE-M3, dense dim 1024). */
export const EMBEDDING_MODEL = {
  name: "BGE-M3",
  dense_dimension: 1024,
} as const;

/** Hybrid search fusion: reciprocal rank fusion, `1 / (k + rank)`, k = 60 by default
 * (apps/api retrieval/interface/router.py `search_hybrid`). */
export const HYBRID_RRF_K_DEFAULT = 60;

/** Fixed ML ensemble weights, from apps/api risk/application/combiner.py `_WEIGHTS`. */
export const ENSEMBLE_WEIGHTS: ReadonlyArray<{ signal: string; weight: number }> = [
  { signal: "Rule engine", weight: 0.4 },
  { signal: "Isolation Forest", weight: 0.3 },
  { signal: "HDBSCAN cohort", weight: 0.15 },
  { signal: "Graph centrality", weight: 0.15 },
];

export interface DataQualitySummary {
  total_reports: number;
  valid_reports: number;
  total_records: number;
  error_count: number;
  warning_count: number;
  /** Valid reports / total reports, null when there are no reports yet. */
  pass_rate: number | null;
}

/** Summarises an engagement's persisted DQ reports (newest first from the API). */
export function summarizeDataQuality(reports: DataQualityReport[]): DataQualitySummary {
  const total_reports = reports.length;
  return {
    total_reports,
    valid_reports: reports.filter((r) => r.is_valid).length,
    total_records: reports.reduce((sum, r) => sum + r.total_records, 0),
    error_count: reports.reduce((sum, r) => sum + r.error_count, 0),
    warning_count: reports.reduce((sum, r) => sum + r.warning_count, 0),
    pass_rate: total_reports === 0 ? null : reports.filter((r) => r.is_valid).length / total_reports,
  };
}

export interface PipelineSummary {
  total: number;
  succeeded: number;
  failed: number;
  running: number;
  pending: number;
  /** Newest run — the API lists runs newest first. Null when there are no runs yet. */
  latest: PipelineRun | null;
}

/** Counts an engagement's pipeline runs by status. */
export function summarizePipelineRuns(runs: PipelineRun[]): PipelineSummary {
  return {
    total: runs.length,
    succeeded: runs.filter((r) => r.status === "succeeded").length,
    failed: runs.filter((r) => r.status === "failed").length,
    running: runs.filter((r) => r.status === "running").length,
    pending: runs.filter((r) => r.status === "pending").length,
    latest: runs[0] ?? null,
  };
}

/** Pass rate of one eval run, null when it evaluated no cases. */
export function evalPassRate(run: EvalRun): number | null {
  if (run.case_count === 0) return null;
  return run.pass_count / run.case_count;
}

/** Mean citation coverage from an eval run's aggregate summary, null when absent/not a number. */
export function evalMeanCoverage(run: EvalRun): number | null {
  const value = run.aggregate["mean_coverage"];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** The stored prompt versions that are live right now — exactly one per role at most
 * (enforced by the partial unique index + `promote` archiving the previous active version). */
export function activePromptVersions(versions: PromptVersion[]): PromptVersion[] {
  return versions.filter((v) => v.status === "active");
}

/** Newest eval run — the API lists runs newest first. Null when there are none yet. */
export function latestEvalRun(runs: EvalRun[]): EvalRun | null {
  return runs[0] ?? null;
}
