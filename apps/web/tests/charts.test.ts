/**
 * Tests for the Phase 4 chart geometry (`src/lib/charts.ts`) — the bars and
 * line points behind the Models drift/calibration charts and the Dashboards
 * trends widget. Pure functions only, no React / backend needed.
 */
import { describe, expect, test } from "vitest";

import { barsFor, linePoints } from "../src/lib/charts";

describe("barsFor", () => {
  test("scales bars as fractions of the largest value", () => {
    expect(
      barsFor([
        { label: "a", value: 4 },
        { label: "b", value: 1 },
        { label: "c", value: 0 },
      ]),
    ).toEqual([
      { label: "a", value: 4, fraction: 1 },
      { label: "b", value: 1, fraction: 0.25 },
      { label: "c", value: 0, fraction: 0 },
    ]);
  });

  test("an all-zero set draws nothing, not a divide-by-zero", () => {
    expect(barsFor([{ label: "a", value: 0 }])).toEqual([
      { label: "a", value: 0, fraction: 0 },
    ]);
    expect(barsFor([])).toEqual([]);
  });
});

describe("linePoints", () => {
  test("spreads points evenly across the width and scales y from 0 to max", () => {
    const points = linePoints([0, 50, 100], 100, 50);
    expect(points).toEqual([
      { x: 0, y: 50 },
      { x: 50, y: 25 },
      { x: 100, y: 0 },
    ]);
  });

  test("a single point sits in the middle; an empty series has no points", () => {
    expect(linePoints([10], 100, 50)).toEqual([{ x: 50, y: 0 }]);
    expect(linePoints([], 100, 50)).toEqual([]);
  });

  test("an all-zero series draws a flat line at the bottom", () => {
    expect(linePoints([0, 0], 100, 50)).toEqual([
      { x: 0, y: 50 },
      { x: 100, y: 50 },
    ]);
  });
});
