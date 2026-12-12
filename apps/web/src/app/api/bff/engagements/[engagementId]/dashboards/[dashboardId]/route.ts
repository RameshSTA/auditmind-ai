import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DashboardConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; dashboardId: string }>;
}

const path = (engagementId: string, dashboardId: string) =>
  `/v1/engagements/${engagementId}/dashboards/${dashboardId}`;

/** GET → one dashboard config. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    const dashboard = await apiFetch<DashboardConfig>(
      persona,
      path(engagementId, dashboardId),
    );
    return NextResponse.json(dashboard);
  });
}

/** PATCH {name?, widgets?} → updates a dashboard config. */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    const body = (await request.json()) as unknown;
    const updated = await apiFetch<DashboardConfig>(
      persona,
      path(engagementId, dashboardId),
      { method: "PATCH", body },
    );
    return NextResponse.json(updated);
  });
}

/** DELETE → soft-deletes a dashboard (history stays auditable). */
export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, dashboardId } = await context.params;
    await apiFetch<unknown>(persona, path(engagementId, dashboardId), {
      method: "DELETE",
    });
    return NextResponse.json({ deleted: true, id: dashboardId });
  });
}
