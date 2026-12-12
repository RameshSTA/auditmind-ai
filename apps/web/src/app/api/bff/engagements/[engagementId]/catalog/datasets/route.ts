import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { CatalogDataset } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's catalog datasets with live row counts (apps/api catalog). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const datasets = await apiFetch<CatalogDataset[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/datasets`,
    );
    return NextResponse.json(datasets);
  });
}
