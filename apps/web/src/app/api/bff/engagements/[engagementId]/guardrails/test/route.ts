import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { GuardrailTestResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * POST {text} → scans one text with the same deterministic injection/PII scanners the graph's
 * guardrails use (agent-orchestrator). No model call, no persistence. `blocked` is true exactly
 * when an injection pattern hits; PII is reported and redacted, never a block.
 */
export function POST(request: Request, _context: RouteContext) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const result = await agentApiFetch<GuardrailTestResult>(persona, "/v1/guardrails/test", {
      method: "POST",
      body,
    });
    return NextResponse.json(result);
  });
}
