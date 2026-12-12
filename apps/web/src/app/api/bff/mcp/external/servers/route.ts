import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ExternalMcpServer } from "@/lib/types";

/** GET → the external MCP server allow-list. */
export function GET() {
  return withSession(async (persona) => {
    const servers = await apiFetch<ExternalMcpServer[]>(
      persona,
      "/v1/mcp/external/servers",
    );
    return NextResponse.json(servers);
  });
}

/** POST → add a server to the allow-list (API enforces the admin gate). */
export function POST(request: Request) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const created = await apiFetch<ExternalMcpServer>(
      persona,
      "/v1/mcp/external/servers",
      { method: "POST", body },
    );
    return NextResponse.json(created, { status: 201 });
  });
}
