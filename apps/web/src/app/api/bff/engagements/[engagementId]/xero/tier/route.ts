import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroConnectionState } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** PATCH → sets the operator-declared Xero tier (unknown / starter / standard / premium). */
export function PATCH(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const state = await apiFetch<XeroConnectionState>(
      persona,
      `/v1/engagements/${engagementId}/xero/tier`,
      { method: "PATCH", body },
    );
    return NextResponse.json(state);
  });
}
