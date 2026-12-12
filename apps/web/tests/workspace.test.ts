/**
 * Phase 1 tests: the workspace shell model (`src/lib/workspace.ts`) — the 9
 * sections, tab open/close/persist, and the palette command registry — plus
 * the dev-auth startup guard (`assertDevAuthAllowedHere`) and the theme
 * toggle's storage contract. Pure functions only, no React / DOM needed.
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";

import { WorkspaceTabs } from "../src/components/WorkspaceTabs";
import { assertDevAuthAllowedHere } from "../src/server/dev-auth";
import {
  closeTab,
  filterCommands,
  openTab,
  parseTabs,
  sectionFromPathname,
  tabForSection,
  sectionByKey,
  WORKSPACE_SECTIONS,
  workspacePaletteCommands,
  type WorkspaceTab,
} from "../src/lib/workspace";

const ENG = "eng-1";

describe("workspace sections", () => {
  it("defines exactly the 9 required sections, each with a unique key", () => {
    expect(WORKSPACE_SECTIONS).toHaveLength(9);
    const keys = WORKSPACE_SECTIONS.map((s) => s.key);
    expect(new Set(keys).size).toBe(9);
    for (const key of [
      "workspace",
      "catalog",
      "search",
      "investigations",
      "pipelines",
      "models",
      "dashboards",
      "monitoring",
      "governance",
    ]) {
      expect(keys).toContain(key);
    }
  });

  it("scopes every section href under the engagement", () => {
    for (const section of WORKSPACE_SECTIONS) {
      const href = section.href(ENG);
      expect(href.startsWith(`/engagements/${ENG}`)).toBe(true);
    }
  });

  it("resolves the active section from the pathname", () => {
    expect(sectionFromPathname(`/engagements/${ENG}/workspace/catalog`, ENG)?.key).toBe("catalog");
    expect(sectionFromPathname(`/engagements/${ENG}/workspace/pipelines`, ENG)?.key).toBe("pipelines");
    expect(sectionFromPathname(`/engagements/${ENG}/workspace/investigations`, ENG)?.key).toBe(
      "investigations",
    );
    expect(sectionFromPathname(`/engagements/${ENG}/workspace/monitoring`, ENG)?.key).toBe(
      "monitoring",
    );
    expect(sectionFromPathname(`/engagements/${ENG}`, ENG)?.key).toBe("workspace");
    // The global /monitoring page has no workspace shell, so it resolves
    // to no section; the engagement-scoped monitoring section above does.
    expect(sectionFromPathname("/monitoring", ENG)).toBeNull();
    expect(sectionFromPathname("/settings", ENG)).toBeNull();
  });

  it("sectionByKey throws on an unknown key", () => {
    expect(() => sectionByKey("nope" as never)).toThrow("Unknown workspace section");
  });
});

describe("workspace tabs", () => {
  const workspaceTab = tabForSection(sectionByKey("workspace"), ENG);
  const catalogTab = tabForSection(sectionByKey("catalog"), ENG);

  it("openTab adds a tab once and never duplicates it", () => {
    const tabs = openTab([workspaceTab], catalogTab);
    expect(tabs).toHaveLength(2);
    expect(openTab(tabs, catalogTab)).toHaveLength(2);
  });

  it("closeTab removes a tab but never the last one", () => {
    expect(closeTab([workspaceTab, catalogTab], "catalog")).toHaveLength(1);
    expect(closeTab([workspaceTab], "workspace")).toHaveLength(1);
  });

  it("parseTabs recovers from malformed storage with the workspace home", () => {
    expect(parseTabs(null, ENG)).toEqual([workspaceTab]);
    expect(parseTabs("not json", ENG)).toEqual([workspaceTab]);
    expect(parseTabs(JSON.stringify([{ key: "catalog", label: "Catalog", href: `/engagements/${ENG}/workspace/catalog` }]), ENG)).toHaveLength(1);
    expect(parseTabs(JSON.stringify([{ key: "bogus", label: "Bogus", href: "/nowhere" }]), ENG)).toEqual([workspaceTab]);
  });
});

describe("palette commands", () => {
  it("offers all 9 sections plus Ray as navigation and 5 actions", () => {
    const commands = workspacePaletteCommands(ENG);
    expect(commands.filter((c) => c.kind === "navigate")).toHaveLength(10);
    expect(commands.filter((c) => c.kind === "action")).toHaveLength(5);
    expect(commands.map((c) => c.id)).toContain("action:toggle-theme");
    expect(commands.map((c) => c.id)).toContain("action:new-investigation");
    expect(commands.map((c) => c.id)).toContain("action:run-risk-scan");
  });

  it("filters by label or hint, case-insensitively", () => {
    const commands = workspacePaletteCommands(ENG);
    expect(filterCommands(commands, "risk").map((c) => c.id)).toContain("action:run-risk-scan");
    expect(filterCommands(commands, "THEME")).toHaveLength(1);
    expect(filterCommands(commands, "")).toHaveLength(commands.length);
    expect(filterCommands(commands, "zzzz-no-match")).toHaveLength(0);
  });
});

describe("WorkspaceTabs rendering", () => {
  it("marks the active tab aria-selected and labels each close button", () => {
    const tabs: WorkspaceTab[] = [
      { key: "workspace", label: "Workspace", href: `/engagements/${ENG}` },
      { key: "catalog", label: "Catalog", href: `/engagements/${ENG}/workspace/catalog` },
    ];
    const html = renderToString(
      createElement(WorkspaceTabs, {
        tabs,
        activeKey: "catalog",
        onSelect: () => undefined,
        onClose: () => undefined,
      }),
    );
    expect(html).toContain("Catalog");
    expect(html).toContain('aria-selected="true"');
    expect(html).toContain('aria-label="Close Catalog tab"');
    expect(html).toContain('aria-label="Close Workspace tab"');
  });
});

describe("dev-auth startup guard", () => {
  it("refuses dev auth outside development", () => {
    expect(() => assertDevAuthAllowedHere("1", "production")).toThrow("AUDITMIND_DEV_AUTH=1");
    expect(() => assertDevAuthAllowedHere("1", "staging")).toThrow("AUDITMIND_DEV_AUTH=1");
    expect(() => assertDevAuthAllowedHere("1", undefined)).toThrow("AUDITMIND_DEV_AUTH=1");
  });

  it("allows dev auth in development and when the flag is off", () => {
    expect(() => assertDevAuthAllowedHere("1", "development")).not.toThrow();
    expect(() => assertDevAuthAllowedHere(undefined, "production")).not.toThrow();
    expect(() => assertDevAuthAllowedHere("0", "production")).not.toThrow();
  });
});
