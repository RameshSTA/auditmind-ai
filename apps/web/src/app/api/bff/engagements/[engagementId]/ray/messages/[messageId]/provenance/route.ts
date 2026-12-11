import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { RayMessageProvenance } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; messageId: string }>;
}

/** GET → how one Ray message was produced: the model and router prompt that made it, the
 * guardrail outcome for the turn, and — for a run-reference message — the investigation run
 * it points at and the path to that run's full provenance. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, messageId } = await context.params;
    const provenance = await agentApiFetch<RayMessageProvenance>(
      persona,
      `/v1/engagements/${engagementId}/ray/messages/${messageId}/provenance`,
    );
    return NextResponse.json(provenance);
  });
}
