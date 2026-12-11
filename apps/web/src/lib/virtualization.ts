/**
 * Row windowing for long tables (Phase 6 perf pass). Pure — the table
 * component owns scroll state and spacer rows; this only computes which
 * rows are visible.
 *
 * Fixed row height is a deliberate trade: these tables render single-line
 * cells (`table-scroll` sets `white-space: nowrap` on its cells), so every
 * row really is the same height. A variable-height table must not use this
 * helper — it would drift out of alignment as rows wrap.
 */

export interface VisibleWindowArgs {
  /** Total rows in the table. */
  total: number;
  /** Current scroll offset of the viewport, px. */
  scrollTop: number;
  /** Height of one row, px (must match the CSS row height). */
  rowHeight: number;
  /** Height of the scroll viewport, px. */
  viewportHeight: number;
  /** Rows rendered beyond the visible edges, so fast scrolling never shows a gap. */
  overscan?: number;
}

export interface VisibleWindow {
  /** Index of the first row to render (inclusive). */
  start: number;
  /** Index of the last row to render (exclusive). */
  end: number;
  /** Blank space above the rendered rows, px. */
  topSpacer: number;
  /** Blank space below the rendered rows, px. */
  bottomSpacer: number;
}

export function visibleWindow({
  total,
  scrollTop,
  rowHeight,
  viewportHeight,
  overscan = 5,
}: VisibleWindowArgs): VisibleWindow {
  if (total <= 0) {
    return { start: 0, end: 0, topSpacer: 0, bottomSpacer: 0 };
  }
  const start = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan);
  const end = Math.min(
    total,
    Math.ceil((scrollTop + viewportHeight) / rowHeight) + overscan,
  );
  return {
    start,
    end,
    topSpacer: start * rowHeight,
    bottomSpacer: (total - end) * rowHeight,
  };
}
