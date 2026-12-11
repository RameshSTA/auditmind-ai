import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; assetId: string }>;
}

/** GET → one asset's version effective at `at` (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const { searchParams } = new URL(request.url);
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/as-of`,
      { searchParams: { at: searchParams.get("at") ?? undefined } },
    );
    return NextResponse.json(result);
  });
}
