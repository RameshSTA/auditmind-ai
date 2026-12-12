import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PipelineRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** POST → re-run one failed pipeline run (idempotent; see apps/api ingestion). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const result = await apiFetch<{ was_rerun: boolean; run: PipelineRun }>(
      persona,
      `/v1/engagements/${engagementId}/pipeline-runs/${runId}/rerun`,
      { method: "POST" },
    );
    return NextResponse.json(result);
  });
}
