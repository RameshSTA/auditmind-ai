import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { KillSwitchState } from "@/lib/types";

/** GET → whether agent runs and LLM calls are currently halted. */
export function GET() {
  return withSession(async (persona) => {
    const state = await agentApiFetch<KillSwitchState>(persona, `/v1/admin/kill-switch`);
    return NextResponse.json(state);
  });
}

/** POST {active, reason} → engage / disengage the kill-switch (Admin only). */
export function POST(request: Request) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const state = await agentApiFetch<KillSwitchState>(persona, `/v1/admin/kill-switch`, {
      method: "POST",
      body,
    });
    return NextResponse.json(state);
  });
}
