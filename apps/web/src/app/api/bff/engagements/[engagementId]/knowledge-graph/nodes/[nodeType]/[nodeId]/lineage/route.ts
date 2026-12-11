import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { NodeLineage } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; nodeType: string; nodeId: string }>;
}

/** GET → one node's lineage chain (document → chunk → embedding → finding → report,
 * or the equivalent real chain for the other node types). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, nodeType, nodeId } = await context.params;
    const lineage = await apiFetch<NodeLineage>(
      persona,
      `/v1/engagements/${engagementId}/knowledge-graph/nodes/${nodeType}/${nodeId}/lineage`,
    );
    return NextResponse.json(lineage);
  });
}
