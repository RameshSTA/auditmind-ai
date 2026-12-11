import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcComment } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; requestId: string }>;
}

/** GET → the request's comment thread. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, requestId } = await context.params;
    const result = await apiFetch<{ comments: PbcComment[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests/${requestId}/comments`,
    );
    return NextResponse.json(result);
  });
}

/** POST → add a comment to the request. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, requestId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcComment>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests/${requestId}/comments`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
