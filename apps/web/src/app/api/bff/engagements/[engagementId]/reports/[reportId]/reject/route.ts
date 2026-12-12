import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { Report } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; reportId: string }>;
}

/** POST → rejects a generated report. Same gates as approve. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, reportId } = await context.params;
    const report = await apiFetch<Report>(
      persona,
      `/v1/engagements/${engagementId}/reports/${reportId}/reject`,
      { method: "POST" },
    );
    return NextResponse.json(report);
  });
}
