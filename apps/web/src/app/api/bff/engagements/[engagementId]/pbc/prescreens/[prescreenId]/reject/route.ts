import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcPrescreen } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; prescreenId: string }>;
}

/** POST → human reject (reason recorded; the request stays open). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, prescreenId } = await context.params;
    const request_body = (await request.json()) as unknown;
    const result = await apiFetch<PbcPrescreen>(
      persona,
      `/v1/engagements/${engagementId}/pbc/prescreens/${prescreenId}/reject`,
      { method: "POST", body: request_body },
    );
    return NextResponse.json(result);
  });
}
