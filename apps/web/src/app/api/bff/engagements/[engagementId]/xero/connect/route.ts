import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → starts the Xero OAuth2 connect flow (PKCE S256); returns the authorisation URL. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const started = await apiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/xero/connect`,
      { method: "POST" },
    );
    return NextResponse.json(started);
  });
}
