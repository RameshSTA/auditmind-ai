/**
 * Public read-only view of a shared dashboard (Phase 4).
 *
 * No session, no layout shell, no actions — the token in the URL is the only
 * credential, and the API endpoint behind it returns aggregates only. An
 * unshared or unknown token renders a plain "not found" page, never a login
 * redirect: there is no account to log in with for a share link.
 */
import { DashboardWidgets } from "@/components/DashboardWidgets";
import type { DashboardConfig, DashboardData } from "@/lib/types";

async function fetchSharedDashboard(token: string): Promise<{
  dashboard: DashboardConfig;
  data: DashboardData;
} | null> {
  // Server-side, straight to the API: the shared endpoint needs no session,
  // and going through the app's own BFF here would add a self-referential
  // localhost hop that breaks the moment the app runs on another host.
  const base = process.env.AUDITMIND_API_BASE_URL ?? "http://localhost:8000";
  const response = await fetch(
    `${base}/v1/dashboards/shared/${encodeURIComponent(token)}`,
    { headers: { Accept: "application/json" }, cache: "no-store" },
  );
  if (!response.ok) return null;
  return (await response.json()) as {
    dashboard: DashboardConfig;
    data: DashboardData;
  };
}

export default async function SharedDashboardPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;
  const shared = await fetchSharedDashboard(token);
  if (shared === null) {
    return (
      <main>
        <h1>Shared dashboard not found</h1>
        <p>
          This link is no longer shared, or never existed. Ask the person who
          shared it for a new link.
        </p>
      </main>
    );
  }
  return (
    <main className="panel-stack">
      <h1>{shared.dashboard.name}</h1>
      <p className="muted">
        Shared read-only view — figures are computed live from the engagement&apos;s
        data.
      </p>
      <DashboardWidgets widgets={shared.dashboard.widgets} data={shared.data} />
    </main>
  );
}
