/**
 * Pure-function tests for src/lib/engineering.ts — the pipeline / data-quality / eval
 * summaries and the repo-config model registry. No React / DOM / backend needed: every helper takes plain data.
 */
import { describe, expect, it } from "vitest";
import {
  ENSEMBLE_WEIGHTS,
  MODEL_REGISTRY,
  activePromptVersions,
  evalMeanCoverage,
  evalPassRate,
  latestEvalRun,
  summarizeDataQuality,
  summarizePipelineRuns,
} from "../src/lib/engineering";
import type {
  DataQualityReport,
  EvalRun,
  PipelineRun,
  PromptVersion,
} from "../src/lib/types";

function pipelineRun(partial: Partial<PipelineRun> & { id: string }): PipelineRun {
  return {
    engagement_id: "eng-1",
    document_id: "doc-1",
    status: "succeeded",
    stage: "chunked",
    rows_in: 10,
    rows_deduped: 1,
    chunks_created: 4,
    error: null,
    started_at: "2026-11-29T00:00:00Z",
    finished_at: "2026-11-29T00:01:00Z",
    archived: false,
    ...partial,
  };
}

function dqReport(partial: Partial<DataQualityReport> & { id: string }): DataQualityReport {
  return {
    engagement_id: "eng-1",
    batch_id: "batch-1",
    total_records: 10,
    error_count: 0,
    warning_count: 1,
    is_valid: true,
    issues: [],
    created_by: "user-1",
    created_at: "2026-11-29T00:00:00Z",
    ...partial,
  };
}

function evalRun(partial: Partial<EvalRun> & { id: string }): EvalRun {
  return {
    engagement_id: "eng-1",
    status: "completed",
    case_count: 4,
    pass_count: 3,
    aggregate: { mean_coverage: 0.75, unknown_citation_count: 0, judge_available: false },
    judge_available: false,
    results: [],
    created_by: "user-1",
    created_at: "2026-11-29T00:00:00Z",
    ...partial,
  };
}

function promptVersion(partial: Partial<PromptVersion> & { id: string }): PromptVersion {
  return {
    role: "retrieval",
    version: 2,
    content: "You are the retrieval agent.",
    model_alias: "primary-model",
    status: "active",
    created_by: "user-1",
    created_at: "2026-11-29T00:00:00Z",
    promoted_at: "2026-11-29T00:00:00Z",
    ...partial,
  };
}

describe("summarizePipelineRuns", () => {
  it("counts by status and takes the newest run as latest", () => {
    const runs = [
      pipelineRun({ id: "newest", status: "failed", error: "parse failed" }),
      pipelineRun({ id: "older", status: "succeeded" }),
      pipelineRun({ id: "oldest", status: "running" }),
    ];
    const summary = summarizePipelineRuns(runs);
    expect(summary.total).toBe(3);
    expect(summary.succeeded).toBe(1);
    expect(summary.failed).toBe(1);
    expect(summary.running).toBe(1);
    expect(summary.pending).toBe(0);
    expect(summary.latest?.id).toBe("newest");
  });
  it("is empty-state safe: no runs means no latest", () => {
    const summary = summarizePipelineRuns([]);
    expect(summary.total).toBe(0);
    expect(summary.latest).toBeNull();
  });
});

describe("summarizeDataQuality", () => {
  it("computes pass rate and totals across reports", () => {
    const reports = [
      dqReport({ id: "r1", is_valid: true, total_records: 10, error_count: 0, warning_count: 2 }),
      dqReport({ id: "r2", is_valid: false, total_records: 5, error_count: 3, warning_count: 0 }),
    ];
    const summary = summarizeDataQuality(reports);
    expect(summary.total_reports).toBe(2);
    expect(summary.valid_reports).toBe(1);
    expect(summary.pass_rate).toBe(0.5);
    expect(summary.total_records).toBe(15);
    expect(summary.error_count).toBe(3);
    expect(summary.warning_count).toBe(2);
  });
  it("pass rate is null with no reports — never a fake 0% or 100%", () => {
    expect(summarizeDataQuality([]).pass_rate).toBeNull();
  });
});

describe("eval run helpers", () => {
  it("pass rate is pass_count / case_count, null with no cases", () => {
    expect(evalPassRate(evalRun({ id: "e1" }))).toBe(0.75);
    expect(evalPassRate(evalRun({ id: "e2", case_count: 0, pass_count: 0 }))).toBeNull();
  });
  it("mean coverage comes from the aggregate, null when absent or not a number", () => {
    expect(evalMeanCoverage(evalRun({ id: "e1" }))).toBe(0.75);
    expect(evalMeanCoverage(evalRun({ id: "e2", aggregate: {} }))).toBeNull();
    expect(
      evalMeanCoverage(evalRun({ id: "e3", aggregate: { mean_coverage: "high" } })),
    ).toBeNull();
  });
  it("latest eval run is the first (newest-first) run, null when none", () => {
    expect(latestEvalRun([evalRun({ id: "newest" }), evalRun({ id: "older" })])?.id).toBe(
      "newest",
    );
    expect(latestEvalRun([])).toBeNull();
  });
});

describe("activePromptVersions", () => {
  it("keeps only active versions", () => {
    const versions = [
      promptVersion({ id: "a", role: "retrieval", status: "active" }),
      promptVersion({ id: "b", role: "retrieval", status: "archived", version: 1 }),
      promptVersion({ id: "c", role: "planner", status: "draft", version: 1 }),
    ];
    expect(activePromptVersions(versions).map((v) => v.id)).toEqual(["a"]);
  });
});

describe("model registry (repo config)", () => {
  it("names the LiteLLM aliases from config/litellm.yaml", () => {
    expect(MODEL_REGISTRY).toEqual([
      expect.objectContaining({ alias: "primary-model", model: "openai/gpt-4o" }),
      expect.objectContaining({ alias: "fast-model", model: "openai/gpt-4o-mini" }),
    ]);
  });
  it("ensemble weights match combiner.py and sum to 1", () => {
    expect(ENSEMBLE_WEIGHTS).toEqual([
      { signal: "Rule engine", weight: 0.4 },
      { signal: "Isolation Forest", weight: 0.3 },
      { signal: "HDBSCAN cohort", weight: 0.15 },
      { signal: "Graph centrality", weight: 0.15 },
    ]);
    const total = ENSEMBLE_WEIGHTS.reduce((sum, w) => sum + w.weight, 0);
    expect(total).toBeCloseTo(1);
  });
});
