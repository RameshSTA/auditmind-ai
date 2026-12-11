import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ExperimentRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** POST {params?, metrics?} → log metrics to a running experiment (merge, never rewrite). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const body = (await request.json()) as unknown;
    const run = await apiFetch<ExperimentRun>(
      persona,
      `/v1/engagements/${engagementId}/risk/experiments/${runId}/metrics`,
      { method: "POST", body },
    );
    return NextResponse.json(run);
  });
}
