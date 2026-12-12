import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { RayMessage } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the calling user's own private Ray thread for this engagement. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const messages = await agentApiFetch<RayMessage[]>(
      persona,
      `/v1/engagements/${engagementId}/ray/messages`,
    );
    return NextResponse.json(messages);
  });
}

/** POST → send one chat turn. agent-orchestrator's router decides to answer directly, invoke a
 * direct action, or hand off to a real investigation — this route is a plain proxy either way. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const messages = await agentApiFetch<RayMessage[]>(
      persona,
      `/v1/engagements/${engagementId}/ray/messages`,
      { method: "POST", body },
    );
    return NextResponse.json(messages, { status: 201 });
  });
}
