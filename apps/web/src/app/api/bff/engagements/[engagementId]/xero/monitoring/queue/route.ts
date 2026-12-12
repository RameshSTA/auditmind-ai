import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroQueueItem } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the triage-first exception queue (open monitoring anomalies, risk-ranked, with cost of waiting). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const queue = await apiFetch<{
      queue: XeroQueueItem[];
      count: number;
      cost_of_waiting_basis: string;
      triage: string;
    }>(persona, `/v1/engagements/${engagementId}/xero/monitoring/queue`);
    return NextResponse.json(queue);
  });
}
