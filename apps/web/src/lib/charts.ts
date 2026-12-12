/**
 * Small, pure chart geometry for the Models and Dashboards panels (Phase 4).
 *
 * These helpers turn numbers into SVG coordinates and nothing else — no DOM,
 * no state — so they are unit-testable without a browser. The panels render
 * the returned bars / points as plain SVG rectangles and polylines.
 */

export interface Bar {
  label: string;
  value: number;
  /** Fraction of the largest value in the set (0 when every value is 0). */
  fraction: number;
}

/** Horizontal bars: each value as a fraction of the largest value. */
export function barsFor(values: { label: string; value: number }[]): Bar[] {
  const max = Math.max(0, ...values.map((v) => v.value));
  return values.map((v) => ({
    label: v.label,
    value: v.value,
    fraction: max > 0 ? v.value / max : 0,
  }));
}

export interface LinePoint {
  x: number;
  y: number;
}

/**
 * Line-chart points for a series, scaled into a `width` × `height` box.
 * The x axis is the series index (evenly spaced); the y axis runs from 0 to
 * the largest value (or 1 when every value is 0, so a flat zero series draws
 * a flat line at the bottom instead of dividing by zero).
 */
export function linePoints(
  values: number[],
  width: number,
  height: number,
): LinePoint[] {
  if (values.length === 0) return [];
  const max = Math.max(1, ...values);
  return values.map((value, i) => ({
    x: values.length === 1 ? width / 2 : (i / (values.length - 1)) * width,
    y: height - (value / max) * height,
  }));
}
