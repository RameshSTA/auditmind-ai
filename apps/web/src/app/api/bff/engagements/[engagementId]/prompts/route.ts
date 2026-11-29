import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { PromptVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * GET ?role= → stored prompt versions, newest first (agent-orchestrator). Prompt versions are
 * global-by-role — they carry no engagement_id — so the engagement in this path only scopes
 * the page, not the data; the `?role=` filter narrows to one agent role. The in-memory
 * version-1 fallback is not listed: it is not a stored version.
 */
export function GET(request: Request, _context: RouteContext) {
  return withSession(async (persona) => {
    const url = new URL(request.url);
    const role = url.searchParams.get("role");
    const path = role ? `/v1/prompts?role=${encodeURIComponent(role)}` : "/v1/prompts";
    const versions = await agentApiFetch<PromptVersion[]>(persona, path);
    return NextResponse.json(versions);
  });
}

/**
 * POST {role, content, model_alias?} → creates a new *draft* prompt version (201). It becomes
 * live only via promote. Writes are gated upstream to Auditor/ComplianceManager JWT roles.
 */
export function POST(request: Request, _context: RouteContext) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const created = await agentApiFetch<PromptVersion>(persona, "/v1/prompts", {
      method: "POST",
      body,
    });
    return NextResponse.json(created, { status: 201 });
  });
}
