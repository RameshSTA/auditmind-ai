import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ChainVerification } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → re-compute the engagement's audit-trail hash chain, oldest first, and report intact or
 * broken. `checked` counts hashed entries actually verified; `legacy_unhashed` counts rows written
 * before chaining existed (reported separately, never as broken). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const verification = await apiFetch<ChainVerification>(
      persona,
      `/v1/engagements/${engagementId}/audit-trail/verify`,
    );
    return NextResponse.json(verification);
  });
}
