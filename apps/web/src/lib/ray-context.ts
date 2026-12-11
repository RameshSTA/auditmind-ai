/**
 * Ray's page context on the legacy engagement section pages. The workspace
 * shell owns the Ray toggle on `/engagements/[id]` and `/workspace/*`, and
 * the standalone `/ray` page is Ray itself — everywhere else in an
 * engagement (the thirteen section pages below) AppChrome supplies the
 * top-bar button and the slide-over, with the section as page context.
 * Pure and unit-tested: the path → context mapping is the part that must
 * never silently drift when routes are added.
 */

/** The legacy engagement section pages that get Ray from AppChrome. */
export const LEGACY_RAY_SECTIONS: Record<string, string> = {
  findings: "Findings",
  "fraud-detection": "Fraud detection",
  investigations: "Investigations",
  "knowledge-graph": "Knowledge graph",
  reports: "Reports",
  risk: "Risk & anomalies",
  evaluation: "Evaluation",
  administration: "Administration",
  "xero-sync": "Xero sync",
  scheduler: "Scheduled jobs",
  pbc: "Evidence requests",
  skills: "Skills",
  mcp: "MCP",
};

export function legacyRayContext(
  pathname: string | null,
): { engagementId: string; label: string } | null {
  if (!pathname) return null;
  const segments = pathname.split("/").filter(Boolean);
  // /engagements/<id>/<section>[/...] — exactly the legacy section pages.
  // /engagements/<id> and /workspace/* already have Ray from WorkspaceShell;
  // /engagements/<id>/ray IS Ray.
  if (segments.length < 3 || segments[0] !== "engagements") return null;
  const engagementId = segments[1];
  const section = segments[2];
  if (!engagementId || !section) return null;
  const label = LEGACY_RAY_SECTIONS[section];
  if (!label) return null;
  return { engagementId, label };
}
