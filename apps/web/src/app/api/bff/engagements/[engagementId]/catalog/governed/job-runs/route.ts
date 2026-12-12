import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → record one job execution (apps/api catalog/governed). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as Record<string, unknown>;
    const run = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/job-runs`,
      { method: "POST", body },
    );
    return NextResponse.json(run, { status: 201 });
  });
}
