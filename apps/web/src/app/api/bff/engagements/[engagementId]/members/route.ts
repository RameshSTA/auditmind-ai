import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { EngagementRosterEntry } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → every member of this engagement and their role — Administration's roster view. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const roster = await apiFetch<EngagementRosterEntry[]>(
      persona,
      `/v1/engagements/${engagementId}/members`,
    );
    return NextResponse.json(roster);
  });
}

/**
 * POST {email, role} → adds an existing user (by email) to the engagement.
 * Compliance Manager / CAE only (API role gate and the
 * `engagement_members_admin_insert` RLS policy). The user must already have
 * an account — there is no invite flow that invents one.
 */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const created = await apiFetch<{
      user_id: string;
      engagement_id: string;
      role: string;
      granted_at: string;
    }>(persona, `/v1/engagements/${engagementId}/members`, {
      method: "POST",
      body,
    });
    return NextResponse.json(created, { status: 201 });
  });
}
