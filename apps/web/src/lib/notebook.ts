/**
 * Pure chart geometry for notebook chart cells — no DOM, no React, so it is
 * unit-testable. Given query rows and the chosen x/y keys, returns one bar per
 * row: the label, the numeric value, and the bar's width as a fraction of the
 * largest value. Non-numeric y values are skipped (a chart cell whose y column
 * is not numeric has nothing to draw, and the caller says so instead of
 * drawing a misleading zero).
 */
export interface ChartBar {
  label: string;
  value: number;
  fraction: number;
}

export function chartBars(
  rows: Record<string, unknown>[],
  xKey: string,
  yKey: string,
): ChartBar[] {
  const bars: ChartBar[] = [];
  for (const row of rows) {
    const rawY = row[yKey];
    if (typeof rawY !== "number" || !Number.isFinite(rawY)) continue;
    bars.push({ label: String(row[xKey] ?? ""), value: rawY, fraction: 0 });
  }
  const max = Math.max(0, ...bars.map((b) => b.value));
  return bars.map((b) => ({ ...b, fraction: max > 0 ? b.value / max : 0 }));
}

/** Parses a cell's stored content field as a string, falling back to "". */
export function contentString(content: Record<string, unknown>, key: string): string {
  const value = content[key];
  return typeof value === "string" ? value : "";
}

/** Parses a cell's stored content field as a number, falling back to undefined. */
export function contentNumber(
  content: Record<string, unknown>,
  key: string,
): number | undefined {
  const value = content[key];
  return typeof value === "number" ? value : undefined;
}
