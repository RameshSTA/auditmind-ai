import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ serverId: string }>;
}

/** POST → disable an allow-listed external MCP server (API enforces the admin gate). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { serverId } = await context.params;
    const result = await apiFetch<{ status: string }>(
      persona,
      `/v1/mcp/external/servers/${serverId}/disable`,
      { method: "POST", body: {} },
    );
    return NextResponse.json(result);
  });
}
