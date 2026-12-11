import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroConnectionState } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → completes the Xero OAuth2 connect flow (code + state + optional tenant_id). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const state = await apiFetch<XeroConnectionState>(
      persona,
      `/v1/engagements/${engagementId}/xero/callback`,
      { method: "POST", body },
    );
    return NextResponse.json(state);
  });
}
