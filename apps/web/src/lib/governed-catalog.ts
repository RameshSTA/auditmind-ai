/**
 * Pure helpers for the governed catalog UI — no DOM, no React, so they are
 * unit-testable. A promotion gate is shown check by check; a null cost is
 * "Unpriced", never "$0.00", because unpriced means unknown, never free.
 */
import type { PromotionGate } from "@/lib/types";

/** The gate's failed (or skipped) checks as human-readable lines. */
export function failedGateChecks(gate: PromotionGate): string[] {
  return Object.entries(gate.checks)
    .filter(([, check]) => !check.passed)
    .map(([metric, check]) => {
      if (check.skipped) return `${metric}: skipped — ${check.reason ?? "no coverage"}`;
      const measured =
        check.measured === null ? "no measurement" : String(check.measured);
      return `${metric}: ${measured} (needs ${check.threshold})`;
    });
}

/** One-line gate verdict for a registry row. */
export function gateVerdict(gate: PromotionGate): string {
  if (gate.passed) return "Gate passed";
  const failed = failedGateChecks(gate);
  return failed.length > 0 ? `Gate failing: ${failed[0]}` : "Gate failing";
}

/** A gateway cost for display. Null is unpriced, never free. */
export function formatGatewayCost(costUsd: number | null): string {
  if (costUsd === null) return "Unpriced";
  return `$${costUsd.toFixed(4)}`;
}

/** Whether an ISO date-time is in the future relative to `now` (default: now). */
export function isFutureDate(iso: string, now: Date = new Date()): boolean {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return false;
  return parsed.getTime() > now.getTime();
}
