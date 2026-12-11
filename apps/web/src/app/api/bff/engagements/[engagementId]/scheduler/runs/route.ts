import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SchedulerRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the scheduler's run history for the engagement (newest first),
 * including the global retention runs. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await apiFetch<{ runs: SchedulerRun[] }>(
      persona,
      `/v1/engagements/${engagementId}/scheduler/runs`,
    );
    return NextResponse.json(runs);
  });
}
