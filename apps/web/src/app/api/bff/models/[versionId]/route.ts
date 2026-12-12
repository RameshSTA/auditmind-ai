import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { LlmModelVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ versionId: string }>;
}

/** GET → one LLM model version, including its eval scores and rollback target. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { versionId } = await context.params;
    const version = await agentApiFetch<LlmModelVersion>(
      persona,
      `/v1/models/${versionId}`,
    );
    return NextResponse.json(version);
  });
}
