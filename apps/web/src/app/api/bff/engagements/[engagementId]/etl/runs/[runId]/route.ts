import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → one ETL run with stage results and DQ outcomes. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await apiFetch<EtlRun>(
      persona,
      `/v1/engagements/${engagementId}/etl/runs/${runId}`,
    );
    return NextResponse.json(run);
  });
}
