import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DashboardConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; dashboardId: string }>;
}

/** POST → unshares a dashboard: clears its token, so the old link stops working immediately. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    const unshared = await apiFetch<DashboardConfig>(
      persona,
      `/v1/engagements/${engagementId}/dashboards/${dashboardId}/unshare`,
      { method: "POST" },
    );
    return NextResponse.json(unshared);
  });
}
