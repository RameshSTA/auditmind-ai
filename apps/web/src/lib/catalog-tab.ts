/** Catalog tab names and the URL parser. Kept out of CatalogPanel.tsx (a client
 * module) so server components can call it: functions exported from a
 * "use client" file cannot be invoked on the server. */
export type CatalogTab = "datasets" | "network" | "governed";

/** Deep-linkable tabs (`/workspace/catalog?tab=governed&subtab=jobs`) so the
 * sidebar's "New job" item lands on the Governed Catalog's Jobs tab. */
export function parseCatalogTab(value: string | null | undefined): CatalogTab {
  if (value === "network" || value === "governed") return value;
  return "datasets";
}
