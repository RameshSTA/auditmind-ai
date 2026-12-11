import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the per-engagement disclosure for this engagement's file. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const disclosure = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/trust/disclosure`,
    );
    return NextResponse.json(disclosure);
  });
}
