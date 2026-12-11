import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { GovernedAsset } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → governed assets, filtered by type / owner / search (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const assets = await apiFetch<GovernedAsset[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets`,
      {
        searchParams: {
          asset_type: searchParams.get("asset_type") ?? undefined,
          owner: searchParams.get("owner") ?? undefined,
          search: searchParams.get("search") ?? undefined,
        },
      },
    );
    return NextResponse.json(assets);
  });
}

/** POST → register one governed asset (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const asset = await apiFetch<GovernedAsset>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/assets`,
      { method: "POST", body },
    );
    return NextResponse.json(asset, { status: 201 });
  });
}
