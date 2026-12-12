import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlLineageEdge } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → pipeline-produced lineage edges for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const edges = await apiFetch<EtlLineageEdge[]>(
      persona,
      `/v1/engagements/${engagementId}/etl/lineage`,
    );
    return NextResponse.json(edges);
  });
}
