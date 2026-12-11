import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { Report } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; reportId: string }>;
}

/**
 * POST → approves a generated report. Compliance Manager / CAE only,
 * draft-only, and never the report's own author (four-eyes, enforced in
 * the API). A decision is terminal — correcting it means generating a new
 * report version.
 */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, reportId } = await context.params;
    const report = await apiFetch<Report>(
      persona,
      `/v1/engagements/${engagementId}/reports/${reportId}/approve`,
      { method: "POST" },
    );
    return NextResponse.json(report);
  });
}
