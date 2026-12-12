import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { ModelEvalSummary } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the per-model eval summary (the A/B comparison: one row per model alias the
 * engagement has eval runs for). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const rows = await agentApiFetch<ModelEvalSummary[]>(
      persona,
      `/v1/engagements/${engagementId}/evals/by-model`,
    );
    return NextResponse.json(rows);
  });
}
