import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the scheduled-job queue (sync / monitoring / digest) with retry state. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const jobs = await apiFetch<{ jobs: XeroJob[] }>(
      persona,
      `/v1/engagements/${engagementId}/xero/jobs`,
    );
    return NextResponse.json(jobs);
  });
}
