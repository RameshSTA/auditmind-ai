import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GovernedAsset } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; assetId: string }>;
}

/** GET → one governed asset (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const asset = await apiFetch<GovernedAsset>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}`,
    );
    return NextResponse.json(asset);
  });
}

/** PATCH → curate one governed asset (apps/api catalog/governed). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const asset = await apiFetch<GovernedAsset>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(asset);
  });
}
