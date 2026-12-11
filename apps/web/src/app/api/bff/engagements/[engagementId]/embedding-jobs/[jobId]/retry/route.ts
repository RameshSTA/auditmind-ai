import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; jobId: string }>;
}

/** POST → retry a failed embedding job (202, runs in the background). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, jobId } = await context.params;
    const job = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/embedding-jobs/${jobId}/retry`,
      { method: "POST" },
    );
    return NextResponse.json(job, { status: 202 });
  });
}
