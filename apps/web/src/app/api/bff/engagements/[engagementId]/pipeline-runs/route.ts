import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PipelineRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → an engagement's ingestion pipeline runs, newest first (apps/api ingestion). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await apiFetch<PipelineRun[]>(
      persona,
      `/v1/engagements/${engagementId}/pipeline-runs`,
    );
    return NextResponse.json(runs);
  });
}
