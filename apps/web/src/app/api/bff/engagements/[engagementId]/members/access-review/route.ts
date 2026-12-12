import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * POST {user_ids} → certifies that the listed members still need access.
 * Changes nothing — it records one append-only `identity.access_reviewed`
 * audit event per reviewed member. Compliance Manager / CAE only.
 */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const result = await apiFetch<{ reviewed_user_ids: string[] }>(
      persona,
      `/v1/engagements/${engagementId}/members/access-review`,
      { method: "POST", body },
    );
    return NextResponse.json(result);
  });
}
