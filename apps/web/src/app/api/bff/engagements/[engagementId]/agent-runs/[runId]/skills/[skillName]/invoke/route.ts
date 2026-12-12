import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string; skillName: string }>;
}

/** POST → invoke a skill (procedure pack) on a run; records which version ran. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId, skillName } = await context.params;
    const result = await agentApiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}/skills/${skillName}/invoke`,
      { method: "POST" },
    );
    return NextResponse.json(result, { status: 201 });
  });
}
