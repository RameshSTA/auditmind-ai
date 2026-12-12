/**
 * Tests for the Phase 5 governance helpers (`src/lib/governance.ts`) — the
 * access-review staleness flag and the audit-trail query builder. Pure
 * functions only, no React / backend needed.
 */
import { describe, expect, test } from "vitest";

import { auditEventsQuery, daysSince } from "../src/lib/governance";

describe("daysSince", () => {
  const now = new Date("2026-12-02T12:00:00Z");

  test("counts whole days between a grant date and now", () => {
    expect(daysSince("2026-12-01T12:00:00Z", now)).toBe(1);
    expect(daysSince("2026-06-05T12:00:00Z", now)).toBe(180);
  });

  test("a future or invalid date is 0, never negative or NaN", () => {
    expect(daysSince("2027-01-01T00:00:00Z", now)).toBe(0);
    expect(daysSince("not-a-date", now)).toBe(0);
  });
});

describe("auditEventsQuery", () => {
  test("builds a query string from the set filters only", () => {
    expect(
      auditEventsQuery({ action: "reporting.report_approved", limit: 200 }),
    ).toBe("?action=reporting.report_approved&limit=200");
    expect(auditEventsQuery({})).toBe("");
  });

  test("trims values and drops blank ones", () => {
    expect(auditEventsQuery({ action: "  ", actorId: " abc " })).toBe("?actor_id=abc");
  });
});
