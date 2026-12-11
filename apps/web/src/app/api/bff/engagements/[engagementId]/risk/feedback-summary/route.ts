import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { FeedbackSummary } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the feedback loop's read side: per-rule disposition counts and false-positive rates,
 * plus the threshold suggestions those dispositions support. Suggestions are proposals only —
 * thresholds never auto-adjust; approval is a separate human act. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const summary = await apiFetch<FeedbackSummary>(
      persona,
      `/v1/engagements/${engagementId}/risk/feedback-summary`,
    );
    return NextResponse.json(summary);
  });
}
