import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → executes the due scheduled jobs for this engagement (the deployment wires its own cron to this endpoint). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const outcomes = await apiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/xero/jobs/run-due`,
      { method: "POST" },
    );
    return NextResponse.json(outcomes);
  });
}
