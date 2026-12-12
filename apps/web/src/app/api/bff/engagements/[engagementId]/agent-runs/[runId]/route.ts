import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { AgentRunSummary } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → one agent run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await agentApiFetch<AgentRunSummary>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}`,
    );
    return NextResponse.json(run);
  });
}
