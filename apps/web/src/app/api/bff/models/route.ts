import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { LlmModelVersion } from "@/lib/types";

/** GET → every LLM model version in the governed registry (all aliases, all statuses). */
export function GET() {
  return withSession(async (persona) => {
    const versions = await agentApiFetch<LlmModelVersion[]>(persona, "/v1/models");
    return NextResponse.json(versions);
  });
}

/** POST → registers a new model version (a challenger in dev, 0% traffic). The agent
 * validates the alias against the gateway config and the approver is the caller. */
export function POST(request: Request) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const version = await agentApiFetch<LlmModelVersion>(persona, "/v1/models", {
      method: "POST",
      body,
    });
    return NextResponse.json(version, { status: 201 });
  });
}
