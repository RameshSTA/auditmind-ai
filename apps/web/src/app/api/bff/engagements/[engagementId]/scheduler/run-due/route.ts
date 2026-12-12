import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SchedulerRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

interface RunDueResult {
  outcomes: { job_id: string; kind: string; status: string; detail: string | null }[];
  retention_run: SchedulerRun | null;
}

/** POST → executes one scheduler pass for the engagement: due jobs from
 * every wired runner, then retention when it is due. Every outcome is
 * recorded in the run history. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<RunDueResult>(
      persona,
      `/v1/engagements/${engagementId}/scheduler/run-due`,
      { method: "POST" },
    );
    return NextResponse.json(result);
  });
}
