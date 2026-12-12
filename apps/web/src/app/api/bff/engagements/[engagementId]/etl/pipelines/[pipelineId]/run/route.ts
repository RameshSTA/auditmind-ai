import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EtlRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; pipelineId: string }>;
}

/** POST → run a pipeline (201). The run executes synchronously and returns its results. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, pipelineId } = await context.params;
    const run = await apiFetch<EtlRun>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines/${pipelineId}/run`,
      { method: "POST", body: {} },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
