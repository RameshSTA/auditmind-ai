import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { StandingEvalRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST {top_k?} → runs the standing set under the engagement's AI settings (its primary
 * model answers, its top_k is the retrieval depth unless the request overrides it), embeds
 * the rule-engine numbers, and persists the run (201). Completing the run clears the config's
 * `eval_pending` flag. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json().catch(() => ({}))) as unknown;
    const run = await agentApiFetch<StandingEvalRun>(
      persona,
      `/v1/engagements/${engagementId}/evals/standing/run`,
      { method: "POST", body },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
