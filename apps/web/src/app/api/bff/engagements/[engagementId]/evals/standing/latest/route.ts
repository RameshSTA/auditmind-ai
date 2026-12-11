import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { StandingEvalRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the most recent standing-eval run for this engagement (what the Evaluation panel
 * and the generated reports render). 404s until one has been run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const run = await agentApiFetch<StandingEvalRun>(
      persona,
      `/v1/engagements/${engagementId}/evals/standing/latest`,
    );
    return NextResponse.json(run);
  });
}
