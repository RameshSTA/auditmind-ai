import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GovernedAssetLineage } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; assetId: string }>;
}

/** GET → the per-asset lineage view (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const lineage = await apiFetch<GovernedAssetLineage>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/lineage`,
    );
    return NextResponse.json(lineage);
  });
}

/** POST → link a parent asset to this asset (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const link = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/lineage`,
      { method: "POST", body },
    );
    return NextResponse.json(link, { status: 201 });
  });
}
