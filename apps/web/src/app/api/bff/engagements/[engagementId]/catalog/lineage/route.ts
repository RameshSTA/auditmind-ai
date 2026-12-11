import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { LineageGraph } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's lineage graph, optionally narrowed to one node. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const graph = await apiFetch<LineageGraph>(
      persona,
      `/v1/engagements/${engagementId}/catalog/lineage`,
      {
        searchParams: {
          node_type: searchParams.get("node_type") ?? undefined,
          node_id: searchParams.get("node_id") ?? undefined,
        },
      },
    );
    return NextResponse.json(graph);
  });
}
