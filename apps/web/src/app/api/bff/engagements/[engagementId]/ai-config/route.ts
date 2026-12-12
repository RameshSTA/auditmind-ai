import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { AiConfig } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's AI settings (safe defaults when no row is stored yet). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const config = await agentApiFetch<AiConfig>(
      persona,
      `/v1/engagements/${engagementId}/ai-config`,
    );
    return NextResponse.json(config);
  });
}

/** PUT → changes the engagement's AI settings (partial update). Any actual change marks the
 * evaluation as pending a re-run (`eval_pending: true`); the UI then offers the re-run whose
 * result it shows. */
export function PUT(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as unknown;
    const config = await agentApiFetch<AiConfig>(
      persona,
      `/v1/engagements/${engagementId}/ai-config`,
      { method: "PUT", body },
    );
    return NextResponse.json(config);
  });
}
