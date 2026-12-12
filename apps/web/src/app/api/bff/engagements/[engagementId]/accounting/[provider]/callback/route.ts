import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; provider: string }>;
}

/** POST → completes the QuickBooks / MYOB OAuth2 connect flow (code +
 * state + tenant id: the QuickBooks realm id or the MYOB company-file
 * GUID from the provider redirect). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, provider } = await context.params;
    const body = (await request.json()) as unknown;
    const state = await apiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/accounting/${provider}/callback`,
      { method: "POST", body },
    );
    return NextResponse.json(state);
  });
}
