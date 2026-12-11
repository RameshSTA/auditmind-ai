/**
 * Tests for the Phase 3 notebook helpers (`src/lib/notebook.ts`) — the chart
 * geometry behind chart cells and the content-field readers. Pure functions
 * only, no React / backend needed.
 */
import { describe, expect, test } from "vitest";

import { chartBars, contentNumber, contentString } from "../src/lib/notebook";

describe("chartBars", () => {
  test("scales bars as fractions of the largest value", () => {
    const bars = chartBars(
      [
        { status: "open", n: 3 },
        { status: "closed", n: 1 },
        { status: "draft", n: 0 },
      ],
      "status",
      "n",
    );
    expect(bars).toEqual([
      { label: "open", value: 3, fraction: 1 },
      { label: "closed", value: 1, fraction: 1 / 3 },
      { label: "draft", value: 0, fraction: 0 },
    ]);
  });

  test("skips rows whose y value is not a number", () => {
    const bars = chartBars(
      [
        { status: "open", n: 3 },
        { status: "unknown", n: "three" },
        { status: "missing" },
      ],
      "status",
      "n",
    );
    expect(bars).toEqual([{ label: "open", value: 3, fraction: 1 }]);
  });

  test("an empty or all-zero input draws nothing, not a divide-by-zero", () => {
    expect(chartBars([], "x", "y")).toEqual([]);
    expect(chartBars([{ x: "a", y: 0 }], "x", "y")).toEqual([
      { label: "a", value: 0, fraction: 0 },
    ]);
  });

  test("labels fall back to an empty string, never 'undefined'", () => {
    const bars = chartBars([{ n: 2 }], "missing_key", "n");
    expect(bars[0]!.label).toBe("");
  });
});

describe("content readers", () => {
  test("contentString returns the string or an empty fallback", () => {
    expect(contentString({ text: "hello" }, "text")).toBe("hello");
    expect(contentString({ text: 42 }, "text")).toBe("");
    expect(contentString({}, "text")).toBe("");
  });

  test("contentNumber returns the number or undefined", () => {
    expect(contentNumber({ limit: 5 }, "limit")).toBe(5);
    expect(contentNumber({ limit: "5" }, "limit")).toBeUndefined();
    expect(contentNumber({}, "limit")).toBeUndefined();
  });
});
