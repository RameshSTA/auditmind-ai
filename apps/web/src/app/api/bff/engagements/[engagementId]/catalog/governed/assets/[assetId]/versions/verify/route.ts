import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; assetId: string }>;
}

/** GET → recompute one asset's hash chain (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/versions/verify`,
    );
    return NextResponse.json(result);
  });
}
