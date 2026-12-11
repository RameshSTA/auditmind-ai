import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlPipeline } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; pipelineId: string }>;
}

/** GET → one pipeline definition. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, pipelineId } = await context.params;
    const pipeline = await apiFetch<EtlPipeline>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines/${pipelineId}`,
    );
    return NextResponse.json(pipeline);
  });
}
