import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ScheduledJob } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; jobId: string }>;
}

/** PATCH → enable or disable a scheduled job (apps/api catalog/governed). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, jobId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const job = await apiFetch<ScheduledJob>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/jobs/${jobId}`,
      { method: "PATCH", body },
    );
    return NextResponse.json(job);
  });
}
