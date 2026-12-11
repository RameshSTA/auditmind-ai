import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GatewaySpend } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → trailing-window gateway spend per model (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const spend = await apiFetch<GatewaySpend>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/gateway/spend`,
      {
        searchParams: {
          window_hours: searchParams.get("window_hours") ?? undefined,
        },
      },
    );
    return NextResponse.json(spend);
  });
}
