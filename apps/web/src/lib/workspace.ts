/**
 * The workspace shell model (Phase 1): the 9 document-first sections, the
 * tab strip, and the command-palette command registry.
 *
 * This module is pure (no React, no router) so it is unit-testable in
 * isolation: sections, tab helpers, and palette commands are all plain data
 * and pure functions. Components (`WorkspaceShell`, `WorkspaceTabs`,
 * `CommandPalette`) render what this module describes; they own no copy of
 * the section list.
 *
 * Sections are the AuditMind document surface: every section is an
 * engagement-scoped route, and opening one adds a tab. Tabs are routes — the
 * active tab is always the current pathname, never a separate piece of
 * state that can drift from the URL.
 */
import {
  BarChart3,
  Boxes,
  FileSearch,
  FlaskConical,
  Gauge,
  LayoutDashboard,
  Network,
  Search,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

import { RayIcon } from "@/components/RayIcon";
import type { NavIcon } from "@/lib/nav";

export type WorkspaceSectionKey =
  | "workspace"
  | "catalog"
  | "search"
  | "investigations"
  | "pipelines"
  | "models"
  | "dashboards"
  | "monitoring"
  | "governance";

export interface WorkspaceSection {
  key: WorkspaceSectionKey;
  label: string;
  /** Short description shown in the palette and the collapsed-nav tooltip. */
  description: string;
  icon: LucideIcon;
  /** Engagement-scoped href. The cross-engagement system view lives at
   * the global `/monitoring` page, reached from the global nav. */
  href: (engagementId: string) => string;
  /** True when the section's pathname matches (active-tab detection). */
  isActive: (pathname: string, engagementId: string) => boolean;
}

function engagementBase(engagementId: string): string {
  return `/engagements/${engagementId}`;
}

export const WORKSPACE_SECTIONS: readonly WorkspaceSection[] = [
  {
    key: "workspace",
    label: "Workspace",
    description: "Evidence home — documents, search, and the day's work.",
    icon: LayoutDashboard,
    href: (id) => engagementBase(id),
    isActive: (p, id) => p === engagementBase(id),
  },
  {
    key: "catalog",
    label: "Catalog",
    description: "Datasets, schema, samples, and lineage for this engagement.",
    icon: Boxes,
    href: (id) => `${engagementBase(id)}/workspace/catalog`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/catalog`),
  },
  {
    key: "search",
    label: "Search",
    description: "Keyword, semantic, and hybrid search over cited evidence.",
    icon: Search,
    href: (id) => `${engagementBase(id)}/workspace/search`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/search`),
  },
  {
    key: "investigations",
    label: "Investigations",
    description: "Agent runs, evidence items, and human review.",
    icon: FileSearch,
    href: (id) => `${engagementBase(id)}/workspace/investigations`,
    isActive: (p, id) =>
      p.startsWith(`${engagementBase(id)}/workspace/investigations`),
  },
  {
    key: "pipelines",
    label: "Pipelines",
    description: "Ingestion runs, embedding queue, and retention.",
    icon: Network,
    href: (id) => `${engagementBase(id)}/workspace/pipelines`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/pipelines`),
  },
  {
    key: "models",
    label: "Models",
    description: "Prompt versions, evals, and the fraud ensemble registry.",
    icon: FlaskConical,
    href: (id) => `${engagementBase(id)}/workspace/models`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/models`),
  },
  {
    key: "dashboards",
    label: "Dashboards",
    description: "Risk heatmaps, trends, and shareable read-only views.",
    icon: BarChart3,
    href: (id) => `${engagementBase(id)}/workspace/dashboards`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/dashboards`),
  },
  {
    key: "monitoring",
    label: "Monitoring",
    description: "Service health and pipeline alerts for this engagement.",
    icon: Gauge,
    href: (id) => `${engagementBase(id)}/workspace/monitoring`,
    isActive: (p, id) =>
      p.startsWith(`${engagementBase(id)}/workspace/monitoring`),
  },
  {
    key: "governance",
    label: "Governance",
    description: "Audit trail, sign-off queue, approvals, and access.",
    icon: ShieldCheck,
    href: (id) => `${engagementBase(id)}/workspace/governance`,
    isActive: (p, id) => p.startsWith(`${engagementBase(id)}/workspace/governance`),
  },
];

export function sectionFromPathname(
  pathname: string,
  engagementId: string,
): WorkspaceSection | null {
  return WORKSPACE_SECTIONS.find((s) => s.isActive(pathname, engagementId)) ?? null;
}

export function sectionByKey(key: WorkspaceSectionKey): WorkspaceSection {
  const section = WORKSPACE_SECTIONS.find((s) => s.key === key);
  if (!section) throw new Error(`Unknown workspace section: ${key}`);
  return section;
}

/** Ray's nav entry — kept beside the sections, not inside them, so the
 * shell can render it with top-level prominence (same treatment the old
 * Sidebar gave it). */
export function raySection(engagementId: string): {
  key: "ray";
  label: string;
  href: string;
  icon: NavIcon;
} {
  return {
    key: "ray",
    label: "Ray",
    href: `${engagementBase(engagementId)}/ray`,
    icon: RayIcon,
  };
}

// --- Tabs (routes) ---

export interface WorkspaceTab {
  key: WorkspaceSectionKey | "ray";
  label: string;
  href: string;
}

export function tabForSection(section: WorkspaceSection, engagementId: string): WorkspaceTab {
  return { key: section.key, label: section.label, href: section.href(engagementId) };
}

/** Opens a tab for `section`, or returns the existing tabs unchanged if one
 * is already open (no duplicate tabs for one section). Pure — the shell
 * persists the result. */
export function openTab(tabs: readonly WorkspaceTab[], tab: WorkspaceTab): WorkspaceTab[] {
  if (tabs.some((t) => t.key === tab.key)) return [...tabs];
  return [...tabs, tab];
}

/** Closes a tab. Never closes the last remaining tab — a workspace with no
 * open document is a dead end, so closing the final tab is a no-op. */
export function closeTab(tabs: readonly WorkspaceTab[], key: WorkspaceTab["key"]): WorkspaceTab[] {
  if (tabs.length <= 1) return [...tabs];
  return tabs.filter((t) => t.key !== key);
}

/** Parses persisted tabs (localStorage JSON). Unknown keys and malformed
 * payloads are dropped, never thrown — a stale tab list must degrade to the
 * workspace home, not crash the shell. */
export function parseTabs(raw: string | null, engagementId: string): WorkspaceTab[] {
  if (!raw) return [tabForSection(sectionByKey("workspace"), engagementId)];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [tabForSection(sectionByKey("workspace"), engagementId)];
    const tabs = parsed
      .filter(
        (t): t is WorkspaceTab =>
          typeof t === "object" &&
          t !== null &&
          "key" in t &&
          "label" in t &&
          "href" in t &&
          typeof (t as WorkspaceTab).key === "string" &&
          typeof (t as WorkspaceTab).label === "string" &&
          typeof (t as WorkspaceTab).href === "string",
      )
      .filter((t) => t.href.includes(engagementId) || t.key === "workspace");
    return tabs.length > 0 ? tabs : [tabForSection(sectionByKey("workspace"), engagementId)];
  } catch {
    return [tabForSection(sectionByKey("workspace"), engagementId)];
  }
}

// --- Command palette: navigation + actions ---

export type PaletteActionId =
  | "toggle-theme"
  | "toggle-sidebar"
  | "toggle-ray"
  | "new-investigation"
  | "run-risk-scan";

export interface PaletteCommand {
  id: string;
  label: string;
  hint: string;
  kind: "navigate" | "action";
  href?: string;
  action?: PaletteActionId;
  /** Data results (findings, documents, vendors) show a matching icon instead of the generic arrow. */
  icon?: "finding" | "document" | "vendor";
}

/** Every command the palette offers in an engagement: the 9 sections +
 * Ray as navigation, plus the actions the keyboard-first workflow
 * needs without a mouse. Action ids are data, not functions — the palette
 * component maps them to real handlers, so this registry stays pure and
 * testable. */
export function workspacePaletteCommands(engagementId: string): PaletteCommand[] {
  const navigate: PaletteCommand[] = [
    ...WORKSPACE_SECTIONS.map((s) => ({
      id: `go:${s.key}`,
      label: s.label,
      hint: s.description,
      kind: "navigate" as const,
      href: s.href(engagementId),
    })),
    {
      id: "go:ray",
      label: "Ray",
      hint: "Ask Ray about this engagement.",
      kind: "navigate",
      href: raySection(engagementId).href,
    },
  ];
  const actions: PaletteCommand[] = [
    {
      id: "action:new-investigation",
      label: "New investigation",
      hint: "Start an agent investigation on this engagement.",
      kind: "action",
      action: "new-investigation",
    },
    {
      id: "action:run-risk-scan",
      label: "Run risk scan",
      hint: "Scan every transaction for anomalies.",
      kind: "action",
      action: "run-risk-scan",
    },
    {
      id: "action:toggle-ray",
      label: "Toggle Ray panel",
      hint: "Show or hide the Ray side panel.",
      kind: "action",
      action: "toggle-ray",
    },
    {
      id: "action:toggle-theme",
      label: "Toggle light / dark theme",
      hint: "Switch the whole app between light and dark.",
      kind: "action",
      action: "toggle-theme",
    },
    {
      id: "action:toggle-sidebar",
      label: "Toggle sidebar",
      hint: "Collapse or expand the left navigation.",
      kind: "action",
      action: "toggle-sidebar",
    },
  ];
  return [...navigate, ...actions];
}

export function filterCommands(commands: readonly PaletteCommand[], query: string): PaletteCommand[] {
  const q = query.trim().toLowerCase();
  if (!q) return [...commands];
  return commands.filter(
    (c) => c.label.toLowerCase().includes(q) || c.hint.toLowerCase().includes(q),
  );
}
