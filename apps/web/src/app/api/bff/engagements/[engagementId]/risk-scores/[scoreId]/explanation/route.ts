import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RiskScoreExplanation } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; scoreId: string }>;
}

/** GET → the explainable form of one stored risk score (per-model contributions). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, scoreId } = await context.params;
    const explanation = await apiFetch<RiskScoreExplanation>(
      persona,
      `/v1/engagements/${engagementId}/risk-scores/${scoreId}/explanation`,
    );
    return NextResponse.json(explanation);
  });
}
