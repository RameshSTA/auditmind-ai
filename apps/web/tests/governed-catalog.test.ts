/**
 * Tests for the Wave 6 governed catalog UI helpers — the pure functions
 * behind the GovernedCatalogPanel. The data itself comes from the API; these
 * pin the display rules: a failing gate names its failed checks, a null
 * cost is "Unpriced" (never "$0.00"), and time travel never accepts a
 * future date as past evidence.
 */
import { describe, expect, test } from "vitest";

import {
  failedGateChecks,
  formatGatewayCost,
  gateVerdict,
  isFutureDate,
} from "../src/lib/governed-catalog";
import type { PromotionGate } from "../src/lib/types";

const PASSING_GATE: PromotionGate = {
  passed: true,
  checks: {
    citation_precision: { threshold: 0.8, measured: 0.92, passed: true },
    citation_recall: { threshold: 0.8, measured: 0.88, passed: true },
  },
};

const FAILING_GATE: PromotionGate = {
  passed: false,
  checks: {
    citation_precision: { threshold: 0.8, measured: 0.71, passed: false },
    citation_recall: { threshold: 0.8, measured: null, passed: false, reason: "no measurement" },
    abstention_rate: {
      threshold: 0.8,
      measured: null,
      passed: false,
      skipped: true,
      reason: "eval set contained no canary questions",
    },
  },
};

describe("gateVerdict", () => {
  test("passes through a passing gate", () => {
    expect(gateVerdict(PASSING_GATE)).toBe("Gate passed");
    expect(failedGateChecks(PASSING_GATE)).toEqual([]);
  });

  test("names the first failed check", () => {
    expect(gateVerdict(FAILING_GATE)).toContain("citation_precision: 0.71");
  });
});

describe("failedGateChecks", () => {
  test("explains a missing measurement instead of skipping it", () => {
    const failed = failedGateChecks(FAILING_GATE);
    expect(failed).toHaveLength(3);
    expect(failed[1]).toBe("citation_recall: no measurement (needs 0.8)");
    expect(failed[2]).toContain("skipped — eval set contained no canary questions");
  });
});

describe("formatGatewayCost", () => {
  test("null cost is unpriced, never free", () => {
    expect(formatGatewayCost(null)).toBe("Unpriced");
  });

  test("a real cost formats to four decimals", () => {
    expect(formatGatewayCost(0.01)).toBe("$0.0100");
    expect(formatGatewayCost(0)).toBe("$0.0000");
  });
});

describe("isFutureDate", () => {
  test("a past date is not in the future", () => {
    expect(isFutureDate("2026-06-30T00:00:00Z", new Date("2026-12-03T00:00:00Z"))).toBe(false);
  });

  test("a future date is in the future, an invalid date is not", () => {
    expect(isFutureDate("2027-01-01T00:00:00Z", new Date("2026-12-03T00:00:00Z"))).toBe(true);
    expect(isFutureDate("not-a-date", new Date("2026-12-03T00:00:00Z"))).toBe(false);
  });
});
