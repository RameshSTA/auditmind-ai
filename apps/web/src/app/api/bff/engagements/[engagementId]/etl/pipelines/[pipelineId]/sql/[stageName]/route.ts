import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; pipelineId: string; stageName: string }>;
}

/** GET → the stored Spark SQL text for one stage, verbatim. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, pipelineId, stageName } = await context.params;
    const result = await apiFetch<{
      pipeline_id: string;
      stage_name: string;
      sql_key: string;
      target_table: string;
      sql: string;
    }>(
      persona,
      `/v1/engagements/${engagementId}/etl/pipelines/${pipelineId}/sql/${stageName}`,
    );
    return NextResponse.json(result);
  });
}
