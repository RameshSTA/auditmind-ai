import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { SkillPack } from "@/lib/types";

/** GET → the skills library (active procedure packs, agent-orchestrator). */
export function GET() {
  return withSession(async (persona) => {
    const packs = await agentApiFetch<SkillPack[]>(persona, "/v1/skills");
    return NextResponse.json(packs);
  });
}
