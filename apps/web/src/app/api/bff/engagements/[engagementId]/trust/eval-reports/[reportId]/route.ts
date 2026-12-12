import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustEvalReport } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; reportId: string }>;
}

/** GET → one published eval report, as published. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, reportId } = await context.params;
    const report = await apiFetch<TrustEvalReport>(
      persona,
      `/v1/engagements/${engagementId}/trust/eval-reports/${reportId}`,
    );
    return NextResponse.json(report);
  });
}
