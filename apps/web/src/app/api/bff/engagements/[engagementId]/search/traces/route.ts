import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RetrievalTrace } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → every persisted retrieval trace for this engagement, newest first. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const traces = await apiFetch<RetrievalTrace[]>(
      persona,
      `/v1/engagements/${engagementId}/search/traces`,
    );
    return NextResponse.json(traces);
  });
}
