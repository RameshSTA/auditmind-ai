/**
 * Tests for the ETL helpers (`src/lib/etl.ts`) — pure functions over the
 * run shape the API returns. No React / backend needed.
 */
import { describe, expect, test } from "vitest";

import { etlDqPassed, etlEngineLabel, etlRunSummary } from "../src/lib/etl";
import type { EtlRun } from "../src/lib/types";

function run(overrides: Partial<EtlRun>): EtlRun {
  return {
    id: "r1",
    pipeline_id: "p1",
    engagement_id: "e1",
    status: "succeeded",
    engine: "sqlite-compat",
    stage_results: [],
    dq_results: [],
    error: null,
    triggered_by: "u1",
    duration_ms: 120,
    started_at: "2026-12-03T00:00:00Z",
    finished_at: "2026-12-03T00:00:01Z",
    ...overrides,
  };
}

describe("etlEngineLabel", () => {
  test("names the compat engine honestly", () => {
    expect(etlEngineLabel("sqlite-compat")).toContain("SQLite compat");
    expect(etlEngineLabel("sqlite-compat")).toContain("no Spark installed");
    expect(etlEngineLabel("pyspark-local")).toBe("PySpark (local mode)");
  });
});

describe("etlRunSummary", () => {
  test("counts stage outcomes and DQ failures", () => {
    const summary = etlRunSummary(
      run({
        stage_results: [
          { stage_name: "a", target_table: "a", status: "succeeded", row_count: 2, duration_ms: 5, error: null, sample_rows: [] },
          { stage_name: "b", target_table: "b", status: "failed", row_count: null, duration_ms: 3, error: "boom", sample_rows: [] },
          { stage_name: "c", target_table: "c", status: "skipped", row_count: null, duration_ms: 0, error: null, sample_rows: [] },
        ],
        dq_results: [
          { check_name: "ok", stage_name: "a", passed: true, actual: 0, threshold: 0, operator: "==", error: null },
          { check_name: "bad", stage_name: "b", passed: false, actual: 3, threshold: 0, operator: "==", error: null },
        ],
      }),
    );
    expect(summary.succeeded).toBe(1);
    expect(summary.failed).toBe(1);
    expect(summary.skipped).toBe(1);
    expect(summary.dqPassed).toBe(1);
    expect(summary.dqTotal).toBe(2);
    expect(summary.dqFailed).toEqual(["b:bad"]);
  });

  test("a run with no DQ checks passes vacuously", () => {
    expect(etlDqPassed(run({}))).toBe(true);
    expect(etlDqPassed(run({ dq_results: [{ check_name: "x", stage_name: "a", passed: false, actual: 1, threshold: 0, operator: "==", error: null }] }))).toBe(false);
  });
});
