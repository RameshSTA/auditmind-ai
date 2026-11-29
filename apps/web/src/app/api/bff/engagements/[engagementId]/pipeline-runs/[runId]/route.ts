import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PipelineRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → one ingestion pipeline run (apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await apiFetch<PipelineRun>(
      persona,
      `/v1/engagements/${engagementId}/pipeline-runs/${runId}`,
    );
    return NextResponse.json(run);
  });
}
