import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { LlmModelVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ versionId: string }>;
}

/** POST → the `rollback` transition on one LLM model version (agent enforces the
 * promotion gate, the traffic rules and the approver requirement). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { versionId } = await context.params;
    const body = (await request.json().catch(() => ({}))) as unknown;
    const version = await agentApiFetch<LlmModelVersion>(
      persona,
      `/v1/models/${versionId}/rollback`,
      { method: "POST", body },
    );
    return NextResponse.json(version);
  });
}
