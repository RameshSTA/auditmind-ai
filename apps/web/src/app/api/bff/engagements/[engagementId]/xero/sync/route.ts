import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroSyncRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → runs an incremental Xero sync (deltas, never a full re-pull) plus the monitoring pass; returns the run with its reconciliation proof. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const run = await apiFetch<XeroSyncRun>(
      persona,
      `/v1/engagements/${engagementId}/xero/sync`,
      { method: "POST" },
    );
    return NextResponse.json(run);
  });
}
