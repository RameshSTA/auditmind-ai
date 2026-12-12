import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroConnectionState } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → disconnects Xero (tokens deleted, jobs disabled, history kept). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const state = await apiFetch<XeroConnectionState>(
      persona,
      `/v1/engagements/${engagementId}/xero/disconnect`,
      { method: "POST" },
    );
    return NextResponse.json(state);
  });
}
