import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { AuditEvent } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * GET ?action=&actor_id=&subject_type=&limit= → the append-only audit trail,
 * newest first. Filters are exact matches; limit defaults to 200 (API cap
 * 1000). There is no write endpoint behind this — the trail only ever grows.
 */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const search = new URL(request.url).search;
    const events = await apiFetch<AuditEvent[]>(
      persona,
      `/v1/engagements/${engagementId}/audit-events${search}`,
    );
    return NextResponse.json(events);
  });
}
