import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { AnomalyExplanation } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; anomalyId: string }>;
}

/** GET → the Wave 8 explanation for one anomaly: plain-language summary,
 *  engine-produced drivers with their numbers, source links, what would
 *  disprove it, confidence with a "why not higher/lower" note, and the
 *  ACFE-benchmark cost of waiting. Requests the LLM leg (`?llm=true`) too:
 *  when the engagement's verbalisation toggle is on, the response carries
 *  the model's verbalisation (or its abstention); when off, no model is
 *  called and the deterministic verbalisation stands. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, anomalyId } = await context.params;
    const explanation = await apiFetch<AnomalyExplanation>(
      persona,
      `/v1/engagements/${engagementId}/anomalies/${anomalyId}/explanation?llm=true`,
    );
    return NextResponse.json(explanation);
  });
}
