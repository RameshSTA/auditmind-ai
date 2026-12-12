import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SchedulerJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → every scheduled job for the engagement (Xero / QuickBooks / MYOB
 * sync + digest, plus retention) with status, next run and last error. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const jobs = await apiFetch<{ jobs: SchedulerJob[] }>(
      persona,
      `/v1/engagements/${engagementId}/scheduler/jobs`,
    );
    return NextResponse.json(jobs);
  });
}
