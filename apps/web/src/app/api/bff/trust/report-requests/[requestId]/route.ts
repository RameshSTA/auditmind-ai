import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustReportRequest } from "@/lib/types";

interface RouteContext {
  params: Promise<{ requestId: string }>;
}

/** PATCH → admin-only status change for one report request. */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { requestId } = await context.params;
    const body = (await request.json()) as unknown;
    const updated = await apiFetch<TrustReportRequest>(
      persona,
      `/v1/trust/report-requests/${requestId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(updated);
  });
}
