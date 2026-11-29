import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { DataQualityReport } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → an engagement's persisted data-quality reports, newest first (apps/api risk). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const reports = await apiFetch<DataQualityReport[]>(
      persona,
      `/v1/engagements/${engagementId}/data-quality-reports`,
    );
    return NextResponse.json(reports);
  });
}
