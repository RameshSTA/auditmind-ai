/** Search workspace tab names and the URL parser. Kept out of SearchWorkspacePanel.tsx (a client
 * module) so server components can call it: functions exported from a "use client" file cannot
 * be invoked on the server. */
export type SearchTab = "search" | "query" | "notebooks";

/** Deep-linkable tabs (`/workspace/search?tab=query|notebooks`) so the sidebar's
 * "New notebook" / "New query" items land on the surface they name, not on Search. */
export function parseSearchTab(value: string | null | undefined): SearchTab {
  if (value === "query" || value === "notebooks") return value;
  return "search";
}
