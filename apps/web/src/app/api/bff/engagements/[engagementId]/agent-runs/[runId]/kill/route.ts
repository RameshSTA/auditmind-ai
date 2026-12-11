import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** POST {reason} → force-kill one agent run (mid-flight, or paused at human
 *  review). The run is persisted as `killed` with its partial step trace
 *  preserved; a run that already finished reports `already_terminal`. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const body = (await request.json()) as unknown;
    const result = await agentApiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}/kill`,
      { method: "POST", body },
    );
    return NextResponse.json(result);
  });
}
