import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { MlExplanation } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; scoreId: string }>;
}

/** GET → top-3 plain-English features behind one stored risk score — what about this transaction
 * looked anomalous. Distinct from the per-signal explanation: this is per-feature. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, scoreId } = await context.params;
    const explanation = await apiFetch<MlExplanation>(
      persona,
      `/v1/engagements/${engagementId}/risk-scores/${scoreId}/ml-explanation`,
    );
    return NextResponse.json(explanation);
  });
}
