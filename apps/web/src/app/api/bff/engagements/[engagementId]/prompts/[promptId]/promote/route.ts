import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { PromptVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; promptId: string }>;
}

/**
 * POST → makes a version the role's active one, archiving the previously active version
 * (agent-orchestrator). The next graph run resolves its system prompts from it.
 */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { promptId } = await context.params;
    const version = await agentApiFetch<PromptVersion>(
      persona,
      `/v1/prompts/${promptId}/promote`,
      { method: "POST" },
    );
    return NextResponse.json(version);
  });
}
