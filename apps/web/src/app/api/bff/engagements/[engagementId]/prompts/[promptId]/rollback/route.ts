import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { PromptVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; promptId: string }>;
}

/**
 * POST → rollback is promote-by-another-name: the chosen (older) version becomes active and
 * the current active one is archived (agent-orchestrator).
 */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { promptId } = await context.params;
    const version = await agentApiFetch<PromptVersion>(
      persona,
      `/v1/prompts/${promptId}/rollback`,
      { method: "POST" },
    );
    return NextResponse.json(version);
  });
}
