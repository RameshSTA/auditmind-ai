import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RetrievalTrace } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; traceId: string }>;
}

/** GET → one persisted retrieval trace: the query, filters, top-K and fusion scores a
 * reviewer needs to re-perform the search. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, traceId } = await context.params;
    const trace = await apiFetch<RetrievalTrace>(
      persona,
      `/v1/engagements/${engagementId}/search/traces/${traceId}`,
    );
    return NextResponse.json(trace);
  });
}
