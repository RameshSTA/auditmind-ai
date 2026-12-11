import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroSyncRun } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → sync-run history (newest first) with reconciliation proofs. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const runs = await apiFetch<{ runs: XeroSyncRun[] }>(
      persona,
      `/v1/engagements/${engagementId}/xero/sync-runs`,
    );
    return NextResponse.json(runs);
  });
}
