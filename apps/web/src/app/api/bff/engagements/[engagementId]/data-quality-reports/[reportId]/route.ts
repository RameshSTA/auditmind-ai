import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DataQualityReport } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; reportId: string }>;
}

/** GET → one persisted data-quality report, including its per-record issues (apps/api risk). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, reportId } = await context.params;
    const report = await apiFetch<DataQualityReport>(
      persona,
      `/v1/engagements/${engagementId}/data-quality-reports/${reportId}`,
    );
    return NextResponse.json(report);
  });
}
