import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { EvalRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → one persisted retrieval-eval run (agent-orchestrator). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await agentApiFetch<EvalRun>(
      persona,
      `/v1/engagements/${engagementId}/evals/runs/${runId}`,
    );
    return NextResponse.json(run);
  });
}
