import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { McpCallLogEntry } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the MCP call log for an engagement (audit evidence). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const entries = await apiFetch<McpCallLogEntry[]>(
      persona,
      `/v1/engagements/${engagementId}/mcp/call-log`,
    );
    return NextResponse.json(entries);
  });
}
