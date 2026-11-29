/**
 * First frontend test in the repo (29 Nov 2026 optimisation).
 * Covers src/lib/nav.ts — the single source of truth for Sidebar and
 * CommandPalette — as pure functions, no React / DOM needed.
 */
import { describe, expect, it } from "vitest";
import {
  copilotNavItem,
  engagementIdFromPathname,
  GLOBAL_NAV_ITEMS,
  workspaceNavItems,
} from "../src/lib/nav";

describe("engagementIdFromPathname", () => {
  it("extracts the engagement id from a workspace path", () => {
    expect(engagementIdFromPathname("/engagements/abc-123/risk")).toBe("abc-123");
  });
  it("returns null outside an engagement", () => {
    expect(engagementIdFromPathname("/engagements")).toBeNull();
    expect(engagementIdFromPathname("/monitoring")).toBeNull();
  });
});

describe("nav items", () => {
  it("global nav links to real routes only", () => {
    for (const item of GLOBAL_NAV_ITEMS) {
      expect(item.href).toMatch(/^\/(engagements|monitoring|settings)/);
    }
  });
  it("workspace nav covers all nine workspaces, each under the engagement", () => {
    const items = workspaceNavItems("eng-1");
    expect(items).toHaveLength(9);
    for (const item of items) {
      expect(item.href.startsWith("/engagements/eng-1")).toBe(true);
    }
    expect(items.map((i) => i.key)).toContain("risk");
  });
  it("copilot nav is engagement-scoped and active on its own pages", () => {
    const item = copilotNavItem("eng-1");
    expect(item.href).toBe("/engagements/eng-1/copilot");
    expect(item.isActive("/engagements/eng-1/copilot")).toBe(true);
    expect(item.isActive("/engagements/eng-1/risk")).toBe(false);
  });
  it("dashboard is active only on the exact engagements list", () => {
    const dashboard = GLOBAL_NAV_ITEMS.find((i) => i.key === "dashboard");
    expect(dashboard?.isActive("/engagements")).toBe(true);
    expect(dashboard?.isActive("/engagements/eng-1")).toBe(false);
  });
});
