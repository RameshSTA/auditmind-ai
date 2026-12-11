import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcRequest } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's evidence requests. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<{ requests: PbcRequest[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests`,
    );
    return NextResponse.json(result);
  });
}

/** POST → create an evidence request (schedules its due-soon nudge). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcRequest>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
