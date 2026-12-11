import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcMagicLink } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; linkId: string }>;
}

/** POST → revoke a magic link. */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, linkId } = await context.params;
    const result = await apiFetch<PbcMagicLink>(
      persona,
      `/v1/engagements/${engagementId}/pbc/magic-links/${linkId}/revoke`,
      { method: "POST" },
    );
    return NextResponse.json(result);
  });
}
