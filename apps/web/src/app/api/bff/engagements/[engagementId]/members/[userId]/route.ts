import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; userId: string }>;
}

/**
 * DELETE → removes a member. Compliance Manager / CAE only (API role gate
 * and the `engagement_members_admin_delete` RLS policy); you cannot remove
 * yourself, and the last member cannot be removed.
 */
export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, userId } = await context.params;
    await apiFetch<unknown>(
      persona,
      `/v1/engagements/${engagementId}/members/${userId}`,
      { method: "DELETE" },
    );
    return NextResponse.json({ removed: true, user_id: userId });
  });
}
