/**
 * Pure helpers over the ETL API shapes (`src/lib/types.ts`) — the run
 * summary the Pipelines panel renders, and the honest engine label. No
 * fetching here; the panel owns that.
 */
import type { EtlRun } from "@/lib/types";

/** The label the UI shows for the engine that actually executed a run. */
export function etlEngineLabel(engine: EtlRun["engine"]): string {
  return engine === "pyspark-local"
    ? "PySpark (local mode)"
    : "SQLite compat — same Spark SQL, no Spark installed";
}

export interface EtlRunSummary {
  succeeded: number;
  failed: number;
  skipped: number;
  dqPassed: number;
  dqTotal: number;
  dqFailed: string[];
}

/** Counts stage outcomes and DQ results for one run. */
export function etlRunSummary(run: EtlRun): EtlRunSummary {
  const summary: EtlRunSummary = {
    succeeded: 0,
    failed: 0,
    skipped: 0,
    dqPassed: 0,
    dqTotal: run.dq_results.length,
    dqFailed: [],
  };
  for (const stage of run.stage_results) {
    if (stage.status === "succeeded") summary.succeeded += 1;
    else if (stage.status === "failed") summary.failed += 1;
    else summary.skipped += 1;
  }
  for (const check of run.dq_results) {
    if (check.passed) summary.dqPassed += 1;
    else summary.dqFailed.push(`${check.stage_name}:${check.check_name}`);
  }
  return summary;
}

/** Whether a run's DQ gate passed (a run with no checks passes vacuously). */
export function etlDqPassed(run: EtlRun): boolean {
  return etlRunSummary(run).dqFailed.length === 0;
}
