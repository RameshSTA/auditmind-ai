import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcReminder } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the scheduled PBC reminders for the engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<{ reminders: PbcReminder[] }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/reminders`,
    );
    return NextResponse.json(result);
  });
}
