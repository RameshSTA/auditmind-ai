import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcSetup } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the PBC setup checklist (inbound email, prescreen mode, ingestion, mail). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<PbcSetup>(persona, `/v1/engagements/${engagementId}/pbc/setup`);
    return NextResponse.json(result);
  });
}
