import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { PromptVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; promptId: string }>;
}

/** GET → one stored prompt version by id (agent-orchestrator). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { promptId } = await context.params;
    const version = await agentApiFetch<PromptVersion>(persona, `/v1/prompts/${promptId}`);
    return NextResponse.json(version);
  });
}
