import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { ReasoningTrace } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; findingId: string }>;
}

/** GET → summarised reasoning traces for one finding (agent-orchestrator). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, findingId } = await context.params;
    const traces = await agentApiFetch<ReasoningTrace[]>(
      persona,
      `/v1/engagements/${engagementId}/findings/${findingId}/reasoning`,
    );
    return NextResponse.json(traces);
  });
}
