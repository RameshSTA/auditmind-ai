import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GatewayEvent } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → LiteLLM gateway calls for the engagement (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const events = await apiFetch<GatewayEvent[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/gateway/events`,
      {
        searchParams: {
          model_alias: searchParams.get("model_alias") ?? undefined,
          user_id: searchParams.get("user_id") ?? undefined,
          limit: searchParams.get("limit") ?? undefined,
        },
      },
    );
    return NextResponse.json(events);
  });
}
