import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { EvalRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → this engagement's persisted retrieval-eval runs, newest first (agent-orchestrator). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await agentApiFetch<EvalRun[]>(
      persona,
      `/v1/engagements/${engagementId}/evals/runs`,
    );
    return NextResponse.json(runs);
  });
}
