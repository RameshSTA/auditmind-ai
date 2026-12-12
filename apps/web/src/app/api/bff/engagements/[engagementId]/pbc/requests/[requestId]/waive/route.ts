import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcRequest } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; requestId: string }>;
}

/** POST → waive an evidence request (not after receipt). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, requestId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcRequest>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests/${requestId}/waive`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
