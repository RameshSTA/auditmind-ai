import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { RunProvenance } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → everything about how one agent run was produced: step trace, prompt versions each
 * node ran on (plus the versions active now), guardrail flags, human decisions, evaluation
 * score, the AI config snapshot the run started under, usage, and the latest standing-eval run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const provenance = await agentApiFetch<RunProvenance>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}/provenance`,
    );
    return NextResponse.json(provenance);
  });
}
