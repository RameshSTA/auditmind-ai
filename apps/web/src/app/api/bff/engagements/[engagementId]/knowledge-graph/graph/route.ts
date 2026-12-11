import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { KnowledgeGraph } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's knowledge graph as nodes + edges, capped at 200 nodes. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const graph = await apiFetch<KnowledgeGraph>(
      persona,
      `/v1/engagements/${engagementId}/knowledge-graph/graph`,
      {
        searchParams: {
          limit: searchParams.get("limit") ?? undefined,
          types: searchParams.get("types") ?? undefined,
        },
      },
    );
    return NextResponse.json(graph);
  });
}
