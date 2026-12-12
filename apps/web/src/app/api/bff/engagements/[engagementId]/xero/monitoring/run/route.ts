import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroMonitoringRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → standalone monitoring re-scan (the sync endpoint already runs this automatically after every sync). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const run = await apiFetch<XeroMonitoringRun>(
      persona,
      `/v1/engagements/${engagementId}/xero/monitoring/run`,
      { method: "POST" },
    );
    return NextResponse.json(run);
  });
}
