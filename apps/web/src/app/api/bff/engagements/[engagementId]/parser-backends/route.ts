import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ParserBackends } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → parser-backend + vision second-reader configuration status (Wave 7). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const status = await apiFetch<ParserBackends>(
      persona,
      `/v1/engagements/${engagementId}/parser-backends`,
    );
    return NextResponse.json(status);
  });
}
