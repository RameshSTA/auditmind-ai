import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlPipeline } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; pipelineId: string }>;
}

/** POST {is_active} → activate / deactivate a pipeline. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, pipelineId } = await context.params;
    const body = (await request.json()) as unknown;
    const pipeline = await apiFetch<EtlPipeline>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines/${pipelineId}/activate`,
      { method: "POST", body },
    );
    return NextResponse.json(pipeline);
  });
}
