/**
 * Small pure helpers for the Wave 2 AI-tools UI (citations, standing evaluation, AI settings).
 * Kept in `lib/` so vitest can cover them without rendering components.
 */
import type { StandingEvalRun } from "@/lib/types";

const CITATION_PATTERN = /\[chunk:([A-Za-z0-9_-]+)\]/g;

/** Every `[chunk:<id>]` citation in a message, in order, deduplicated. */
export function extractChunkCitations(content: string): string[] {
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const match of content.matchAll(CITATION_PATTERN)) {
    const id = match[1];
    if (id === undefined || seen.has(id)) continue;
    seen.add(id);
    ids.push(id);
  }
  return ids;
}

/**
 * Rewrites `[chunk:<id>]` tokens as Markdown links (`[chunk <id>](#chunk-<id>)`) so
 * ReactMarkdown renders them as clickable citations; the Ray panel's link override turns
 * those into chunk-viewer opens. Text without citations is returned unchanged.
 */
export function withCitationLinks(content: string): string {
  return content.replace(CITATION_PATTERN, "[chunk $1](#chunk-$1)");
}

/** A 0–1 score as a whole percent, or "—" when there is no score to show. */
export function formatScore(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(0)}%`;
}

export interface StandingRuleRow {
  rule: string;
  precision: number | null;
  recall: number | null;
  definitional: boolean;
}

/**
 * The per-rule precision/recall rows from a standing run's embedded `rule_metrics`
 * (the API standing-eval shape), read defensively: a missing or malformed entry is
 * skipped, never rendered as an invented number.
 */
export function standingRuleRows(run: StandingEvalRun | null): StandingRuleRow[] {
  if (!run || !run.rule_metrics || typeof run.rule_metrics !== "object") return [];
  const rules = (run.rule_metrics as Record<string, unknown>).rules;
  if (!Array.isArray(rules)) return [];
  const rows: StandingRuleRow[] = [];
  for (const rule of rules) {
    if (!rule || typeof rule !== "object") continue;
    const entry = rule as Record<string, unknown>;
    const precision = typeof entry.precision === "number" ? entry.precision : null;
    const recall = typeof entry.recall === "number" ? entry.recall : null;
    if (precision === null && recall === null) continue;
    rows.push({
      rule: String(entry.rule ?? ""),
      precision,
      recall,
      definitional: entry.definitional === true,
    });
  }
  return rows;
}

/** The Benford observation line from a standing run's embedded `rule_metrics`, or null. */
export function standingBenfordNote(run: StandingEvalRun | null): string | null {
  if (!run || !run.rule_metrics || typeof run.rule_metrics !== "object") return null;
  const metrics = run.rule_metrics as Record<string, unknown>;
  if (metrics.benford_fired !== true) return null;
  const mad = metrics.benford_mad;
  return `Benford deviation fired (MAD ${typeof mad === "number" ? mad.toFixed(4) : "—"}) — population-level observation, not scored as precision/recall.`;
}
