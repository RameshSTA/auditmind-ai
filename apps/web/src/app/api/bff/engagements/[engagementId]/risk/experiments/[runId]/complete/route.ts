import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ExperimentRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; runId: string }>;
}

/** POST {status: "completed" | "failed"} → finish an experiment run. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, runId } = await context.params;
    const body = (await request.json()) as unknown;
    const run = await apiFetch<ExperimentRun>(
      persona,
      `/v1/engagements/${engagementId}/risk/experiments/${runId}/complete`,
      { method: "POST", body },
    );
    return NextResponse.json(run);
  });
}
