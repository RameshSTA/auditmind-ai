import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { EvalRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * POST {cases:[{answer, passages:[{chunk_id, text}]}]} → runs deterministic citation-hygiene
 * evals over the supplied cases and persists the run (201, agent-orchestrator). The LLM-as-judge
 * score runs when a provider is configured and degrades to `judge_available: false` when it is
 * not — the run still completes.
 */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const run = await agentApiFetch<EvalRun>(
      persona,
      `/v1/engagements/${engagementId}/evals/run`,
      { method: "POST", body },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
