import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DashboardConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → this engagement's saved dashboards, newest first. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const dashboards = await apiFetch<DashboardConfig[]>(
      persona,
      `/v1/engagements/${engagementId}/dashboards`,
    );
    return NextResponse.json(dashboards);
  });
}

/** POST {name, widgets} → creates a dashboard (201). Numbers are computed live, never stored. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const created = await apiFetch<DashboardConfig>(
      persona,
      `/v1/engagements/${engagementId}/dashboards`,
      { method: "POST", body },
    );
    return NextResponse.json(created, { status: 201 });
  });
}
