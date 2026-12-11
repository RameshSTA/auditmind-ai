import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RiskScoreExplanation } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST {rule_severity?, isolation_forest_score?, hdbscan_is_noise?, vendor_transaction_count?, weights?}
 *  → what-if score through the real ensemble combiner, with its explanation. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const explanation = await apiFetch<RiskScoreExplanation>(
      persona,
      `/v1/engagements/${engagementId}/risk/playground`,
      { method: "POST", body },
    );
    return NextResponse.json(explanation);
  });
}
