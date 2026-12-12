/**
 * The single source of truth for "what pages exist and where do they link" — shared by Sidebar.tsx
 * and CommandPalette.tsx so the two navigation surfaces can't drift out of sync with each other.
 */
import type { ComponentType } from "react";
import {
  AlertTriangle,
  BarChart3,
  BookOpen,
  Clock,
  FileSearch,
  FileText,
  FileUp,
  FlaskConical,
  Gauge,
  Inbox,
  LayoutDashboard,
  Plug,
  RefreshCw,
  Network,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Users,
} from "lucide-react";

import { RayIcon } from "@/components/RayIcon";
import { WORKSPACE_SECTIONS, type WorkspaceSectionKey } from "@/lib/workspace";

/**
 * The icon a nav item renders: a lucide icon, or Ray's own mark. Both accept
 * the `size` / `className` props the sidebar passes, so either can stand in.
 */
export type NavIcon = ComponentType<{
  size?: number | string;
  strokeWidth?: number | string;
  className?: string;
  "aria-hidden"?: boolean | "true" | "false";
}>;

export type NavItem = {
  key: string;
  label: string;
  href: string;
  icon: NavIcon;
  isActive: (pathname: string) => boolean;
};

export function engagementIdFromPathname(pathname: string): string | null {
  const match = /^\/engagements\/([^/]+)/.exec(pathname);
  return match?.[1] ?? null;
}

export const GLOBAL_NAV_ITEMS: readonly NavItem[] = [
  {
    key: "dashboard",
    label: "Dashboard",
    href: "/engagements",
    icon: LayoutDashboard,
    isActive: (p) => p === "/engagements",
  },
  {
    key: "monitoring",
    label: "Monitoring",
    href: "/monitoring",
    icon: Gauge,
    isActive: (p) => p === "/monitoring",
  },
  {
    key: "trust-centre",
    label: "Trust Centre",
    href: "/trust-centre",
    icon: ShieldCheck,
    isActive: (p) => p === "/trust-centre",
  },
];

export const SETTINGS_NAV_ITEM: NavItem = {
  key: "settings",
  label: "Settings",
  href: "/settings",
  icon: Sliders,
  isActive: (p) => p === "/settings",
};

/**
 * The sidebar's "New" menu — every item navigates to a real route that
 * exists, never a dead end. Notebooks and the query editor both live on the
 * Search section page (that page's tabs hold them; there is no separate
 * notebook/query route), so both items land there with `?tab=` selecting the
 * surface they name. "New job" lands on the Governed Catalog's Jobs tab —
 * that is where jobs are created (name, kind, cron) and toggled; the
 * scheduler page only runs jobs that already exist.
 */
export function newMenuItems(engagementId: string): NavItem[] {
  const base = `/engagements/${engagementId}`;
  return [
    {
      key: "new-investigation",
      label: "New investigation",
      href: `${base}/workspace/investigations`,
      icon: FileSearch,
      isActive: (p) => p.startsWith(`${base}/workspace/investigations`),
    },
    {
      key: "upload-evidence",
      label: "Upload evidence",
      href: `${base}#doc-upload`,
      icon: FileUp,
      isActive: (p) => p === base,
    },
    {
      key: "new-notebook",
      label: "New notebook",
      href: `${base}/workspace/search?tab=notebooks`,
      icon: BookOpen,
      isActive: (p) => p.startsWith(`${base}/workspace/search`),
    },
    {
      key: "new-query",
      label: "New query",
      href: `${base}/workspace/search?tab=query`,
      icon: Search,
      isActive: (p) => p.startsWith(`${base}/workspace/search`),
    },
    {
      key: "new-dashboard",
      label: "New dashboard",
      href: `${base}/workspace/dashboards`,
      icon: BarChart3,
      isActive: (p) => p.startsWith(`${base}/workspace/dashboards`),
    },
    {
      key: "new-job",
      label: "New job",
      href: `${base}/workspace/catalog?tab=governed&subtab=jobs`,
      icon: Clock,
      isActive: (p) => p.startsWith(`${base}/workspace/catalog`),
    },
  ];
}

export interface SidebarGroup {
  /** Empty label renders the group without a heading (the signed-out /
   * no-engagement list). */
  label: string;
  items: NavItem[];
}

/**
 * The ONE merged sidebar nav: the 9 workspace sections from
 * `@/lib/workspace` plus the legacy engagement pages from
 * `workspaceNavItems` and the global pages — no duplicates. Monitoring
 * appears once (the workspace section, in Audit Assurance); Investigations
 * appears once (the workspace section, in Workspace); the legacy
 * "Documents & Evidence" item is dropped because it is the same route as
 * the Workspace section home. Legacy pages slot into the group they belong
 * to: Knowledge Graph with the evidence surfaces, Evaluation with the
 * analytics surfaces, Findings / Risk / Fraud / Reports with the assurance
 * surfaces.
 *
 * Outside an engagement there is no engagement id to scope routes with, so
 * the sidebar is just the global pages (Dashboard, Monitoring, Trust
 * Centre) — Settings is pinned at the bottom by the sidebar itself.
 */
export function sidebarGroups(engagementId: string | null): SidebarGroup[] {
  if (!engagementId) {
    return [{ label: "", items: [...GLOBAL_NAV_ITEMS] }];
  }
  const section = (key: WorkspaceSectionKey): NavItem => {
    const s = WORKSPACE_SECTIONS.find((x) => x.key === key);
    if (!s) throw new Error(`Unknown workspace section: ${key}`);
    return {
      key: s.key,
      label: s.label,
      href: s.href(engagementId),
      icon: s.icon,
      isActive: (p) => s.isActive(p, engagementId),
    };
  };
  const legacy = new Map(
    workspaceNavItems(engagementId).map((item) => [item.key, item]),
  );
  const pick = (key: string): NavItem => {
    const item = legacy.get(key);
    if (!item) throw new Error(`Unknown legacy nav item: ${key}`);
    return item;
  };
  const trustCentre = GLOBAL_NAV_ITEMS.find((i) => i.key === "trust-centre");
  if (!trustCentre) throw new Error("Trust Centre missing from global nav");
  return [
    {
      label: "Workspace",
      items: [
        section("workspace"),
        section("catalog"),
        section("search"),
        section("investigations"),
        pick("knowledge-graph"),
      ],
    },
    {
      label: "Data Engineering",
      items: [section("pipelines"), pick("xero-sync"), pick("scheduler")],
    },
    {
      label: "Analytics",
      items: [section("dashboards"), section("models"), pick("evaluation")],
    },
    {
      label: "AI/ML",
      items: [rayNavItem(engagementId), pick("skills"), pick("mcp")],
    },
    {
      label: "Audit Assurance",
      items: [
        section("monitoring"),
        pick("findings"),
        pick("risk"),
        pick("fraud-detection"),
        pick("reports"),
        pick("pbc"),
        trustCentre,
        section("governance"),
      ],
    },
    { label: "Administration", items: [pick("administration")] },
  ];
}
export function rayNavItem(engagementId: string): NavItem {
  const href = `/engagements/${engagementId}/ray`;
  return {
    key: "ray",
    label: "Ray",
    href,
    icon: RayIcon,
    isActive: (p) => p.startsWith(href),
  };
}

export function workspaceNavItems(engagementId: string): NavItem[] {
  const base = `/engagements/${engagementId}`;
  return [
    { key: "evidence", label: "Documents & Evidence", href: base, icon: Search, isActive: (p) => p === base },
    {
      key: "findings",
      label: "Findings",
      href: `${base}/findings`,
      icon: FileText,
      isActive: (p) => p.startsWith(`${base}/findings`),
    },
    {
      key: "risk",
      label: "Risk & Anomalies",
      href: `${base}/risk`,
      icon: ShieldAlert,
      isActive: (p) => p.startsWith(`${base}/risk`),
    },
    {
      key: "fraud-detection",
      label: "Fraud Detection",
      href: `${base}/fraud-detection`,
      icon: AlertTriangle,
      isActive: (p) => p.startsWith(`${base}/fraud-detection`),
    },
    {
      key: "investigations",
      label: "Investigations",
      href: `${base}/workspace/investigations`,
      icon: FileSearch,
      isActive: (p) => p.startsWith(`${base}/workspace/investigations`),
    },
    {
      key: "knowledge-graph",
      label: "Knowledge Graph",
      href: `${base}/knowledge-graph`,
      icon: Network,
      isActive: (p) => p.startsWith(`${base}/knowledge-graph`),
    },
    {
      key: "reports",
      label: "Reports",
      href: `${base}/reports`,
      icon: FileText,
      isActive: (p) => p.startsWith(`${base}/reports`),
    },
    {
      key: "evaluation",
      label: "Evaluation",
      href: `${base}/evaluation`,
      icon: FlaskConical,
      isActive: (p) => p.startsWith(`${base}/evaluation`),
    },
    {
      key: "xero-sync",
      label: "Xero Sync",
      href: `${base}/xero-sync`,
      icon: RefreshCw,
      isActive: (p) => p.startsWith(`${base}/xero-sync`),
    },
    {
      key: "scheduler",
      label: "Scheduled Jobs",
      href: `${base}/scheduler`,
      icon: Clock,
      isActive: (p) => p.startsWith(`${base}/scheduler`),
    },
    {
      key: "pbc",
      label: "PBC Client Portal",
      href: `${base}/pbc`,
      icon: Inbox,
      isActive: (p) => p.startsWith(`${base}/pbc`),
    },
    {
      key: "skills",
      label: "Skills",
      href: `${base}/skills`,
      icon: BookOpen,
      isActive: (p) => p.startsWith(`${base}/skills`),
    },
    {
      key: "mcp",
      label: "MCP Tools",
      href: `${base}/mcp`,
      icon: Plug,
      isActive: (p) => p.startsWith(`${base}/mcp`),
    },
    {
      key: "administration",
      label: "Administration",
      href: `${base}/administration`,
      icon: Users,
      isActive: (p) => p.startsWith(`${base}/administration`),
    },
  ];
}
