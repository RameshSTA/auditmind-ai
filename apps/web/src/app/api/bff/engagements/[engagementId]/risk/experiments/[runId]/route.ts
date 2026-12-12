import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ExperimentRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** GET → one experiment run. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const run = await apiFetch<ExperimentRun>(
      persona,
      `/v1/engagements/${engagementId}/risk/experiments/${runId}`,
    );
    return NextResponse.json(run);
  });
}
