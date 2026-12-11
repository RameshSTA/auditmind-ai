import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { FindingChallengeResponse, SubagentActivity } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; findingId: string }>;
}

/** GET → the stored second-model challenge history for one finding
 *  (challenger + adjudicator steps, oldest first). POST → run a new
 *  second-model challenge on a high/critical finding; the body carries the
 *  draft text, the engine-produced drivers it may rest on, the severity,
 *  and the alias that drafted it. Disagreement routes to the adjudicator
 *  in the orchestrator — the response says so explicitly. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, findingId } = await context.params;
    const challenges = await agentApiFetch<SubagentActivity[]>(
      persona,
      `/v1/engagements/${engagementId}/findings/${findingId}/challenges`,
    );
    return NextResponse.json(challenges);
  });
}

export async function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, findingId } = await context.params;
    const body = (await request.json()) as {
      draft_text: string;
      drivers: string[];
      severity: string;
      draft_model_alias: string;
      run_id?: string;
    };
    const result = await agentApiFetch<FindingChallengeResponse>(
      persona,
      `/v1/engagements/${engagementId}/findings/${findingId}/challenge`,
      { method: "POST", body },
    );
    return NextResponse.json(result, { status: 201 });
  });
}
