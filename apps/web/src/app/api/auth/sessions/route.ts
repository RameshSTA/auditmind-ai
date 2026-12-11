/** GET → the signed-in user's sessions (devices), newest first. */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SessionSummary } from "@/lib/types";

export function GET() {
  return withSession(async (persona) => {
    const sessions = await apiFetch<SessionSummary[]>(persona, "/v1/me/sessions");
    return NextResponse.json(sessions);
  });
}
