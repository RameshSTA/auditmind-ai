import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → ETL run history (optional ?pipeline_id= filter). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const pipelineId = new URL(request.url).searchParams.get("pipeline_id") ?? undefined;
    const runs = await apiFetch<EtlRun[]>(
      persona,
      `/v1/engagements/${engagementId}/etl/runs`,
      { searchParams: pipelineId ? { pipeline_id: pipelineId } : {} },
    );
    return NextResponse.json(runs);
  });
}
