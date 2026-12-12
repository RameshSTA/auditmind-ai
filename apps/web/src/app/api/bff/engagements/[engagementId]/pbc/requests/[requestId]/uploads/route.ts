import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcUpload } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; requestId: string }>;
}

/** GET → all versions of the request's uploads (superseded included). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, requestId } = await context.params;
    const result = await apiFetch<{ uploads: PbcUpload[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests/${requestId}/uploads`,
      { searchParams: { include_superseded: "true" } },
    );
    return NextResponse.json(result);
  });
}
