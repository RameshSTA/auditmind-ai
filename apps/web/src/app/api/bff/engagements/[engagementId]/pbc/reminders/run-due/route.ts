import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → run due reminders (lists them when no mail service is wired). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<{
      due: number;
      sent: number;
      mail_configured: boolean;
      delivery: string;
      reminder_ids: string[];
    }>(
      persona,
      `/v1/engagements/${engagementId}/pbc/reminders/run-due`,
      { method: "POST" },
    );
    return NextResponse.json(result);
  });
}
