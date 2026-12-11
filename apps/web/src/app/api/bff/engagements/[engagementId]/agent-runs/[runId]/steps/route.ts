import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { RunStep } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → the durable step trace for one agent run (node, duration, output keys). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const steps = await agentApiFetch<RunStep[]>(
      persona,
      `/v1/engagements/${engagementId}/agent-runs/${runId}/steps`,
    );
    return NextResponse.json(steps);
  });
}
