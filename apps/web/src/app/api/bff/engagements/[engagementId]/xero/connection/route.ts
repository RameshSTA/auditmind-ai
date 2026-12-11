import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroConnectionState } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the Xero connection state for an engagement (configured / connected / tenant / token health / tier / lock dates / daily budget). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const state = await apiFetch<XeroConnectionState>(
      persona,
      `/v1/engagements/${engagementId}/xero/connection`,
    );
    return NextResponse.json(state);
  });
}
