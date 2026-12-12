import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GoldMarts } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → gold-mart analytics: findings by severity, risk by vendor, trends, top findings. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const marts = await apiFetch<GoldMarts>(
      persona,
      `/v1/engagements/${engagementId}/analytics/gold-marts`,
    );
    return NextResponse.json(marts);
  });
}
