import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { McpServerSummary } from "@/lib/types";

/** GET → the built-in MCP servers and their tools. */
export function GET() {
  return withSession(async (persona) => {
    const servers = await apiFetch<McpServerSummary[]>(persona, "/v1/mcp/servers");
    return NextResponse.json(servers);
  });
}
