import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TimeTravelSnapshot } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's governed evidence as of `at` (apps/api catalog/governed). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const snapshot = await apiFetch<TimeTravelSnapshot>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/time-travel`,
      { searchParams: { at: searchParams.get("at") ?? undefined } },
    );
    return NextResponse.json(snapshot);
  });
}
