import { NextResponse } from "next/server";

import { apiFetchBinary } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → the upstream SSE stream for one pipeline run, passed straight
 * through (same streaming shape as the CSV export route). The browser's
 * `EventSource` connects here; the BFF never buffers events, so a run's
 * status updates reach the panel as they happen. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const upstream = await apiFetchBinary(
      persona,
      `/v1/engagements/${engagementId}/pipeline-runs/${runId}/events`,
    );
    return new NextResponse(upstream.body, {
      status: 200,
      headers: {
        "content-type": "text/event-stream",
        "cache-control": "no-cache",
        connection: "keep-alive",
      },
    });
  });
}
