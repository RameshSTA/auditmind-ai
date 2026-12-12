import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { CatalogDataset, DatasetDetail } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; datasetKey: string }>;
}

/** GET → one dataset's schema, sample rows and status breakdown (apps/api catalog). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, datasetKey } = await context.params;
    const detail = await apiFetch<DatasetDetail>(
      persona,
      `/v1/engagements/${engagementId}/catalog/datasets/${datasetKey}`,
    );
    return NextResponse.json(detail);
  });
}

/** PATCH → curate one dataset: owner / description / tags (apps/api catalog). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, datasetKey } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const dataset = await apiFetch<CatalogDataset>(
      persona,
      `/v1/engagements/${engagementId}/catalog/datasets/${datasetKey}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(dataset);
  });
}
