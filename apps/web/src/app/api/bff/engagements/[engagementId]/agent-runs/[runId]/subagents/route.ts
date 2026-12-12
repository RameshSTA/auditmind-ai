import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { SubagentActivity } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → subagent activity (explorer / reviewer / adjudicator) for one run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const activities = await agentApiFetch<SubagentActivity[]>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}/subagents`,
    );
    return NextResponse.json(activities);
  });
}
