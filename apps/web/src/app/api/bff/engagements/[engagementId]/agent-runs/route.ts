import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { AgentRunSummary } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → agent runs for the engagement (agent-orchestrator). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await agentApiFetch<AgentRunSummary[]>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs`,
    );
    return NextResponse.json(runs);
  });
}
