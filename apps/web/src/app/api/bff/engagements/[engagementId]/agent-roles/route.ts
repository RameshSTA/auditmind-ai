import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { AgentRoleDef } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the multi-agent runtime's role registry (agent-orchestrator). */
export function GET(_request: Request, _context: RouteContext) {
  return withSession(async (persona) => {
    const roles = await agentApiFetch<AgentRoleDef[]>(persona, `/v1/agent-roles`);
    return NextResponse.json(roles);
  });
}
