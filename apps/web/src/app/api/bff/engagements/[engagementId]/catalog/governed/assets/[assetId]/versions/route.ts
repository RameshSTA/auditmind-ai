import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GovernedAssetVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; assetId: string }>;
}

/** GET → one asset's immutable versions, oldest first (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const versions = await apiFetch<GovernedAssetVersion[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/versions`,
    );
    return NextResponse.json(versions);
  });
}

/** POST → record a correction as a new immutable version (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, assetId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const version = await apiFetch<GovernedAssetVersion>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets/${assetId}/versions`,
      { method: "POST", body },
    );
    return NextResponse.json(version, { status: 201 });
  });
}
