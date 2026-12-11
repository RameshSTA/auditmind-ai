import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DashboardConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; dashboardId: string }>;
}

/** POST → shares a dashboard: issues (or reuses) its token and returns the config. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    const shared = await apiFetch<DashboardConfig>(
      persona,
      `/v1/engagements/${engagementId}/dashboards/${dashboardId}/share`,
      { method: "POST" },
    );
    return NextResponse.json(shared);
  });
}
