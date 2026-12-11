import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DashboardConfig, DashboardData } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; dashboardId: string }>;
}

/** GET → the dashboard's widgets computed live from the engagement's real tables. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    const result = await apiFetch<{ dashboard: DashboardConfig; data: DashboardData }>(
      persona,
      `/v1/engagements/${engagementId}/dashboards/${dashboardId}/data`,
    );
    return NextResponse.json(result);
  });
}
