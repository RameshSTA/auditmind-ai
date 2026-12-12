import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";
import type { SkillPack } from "@/lib/types";

interface RouteContext {
  params: Promise<{ skillName: string }>;
}

/** GET → one skill pack (its active version). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { skillName } = await context.params;
    const pack = await agentApiFetch<SkillPack>(
      persona,
      `/v1/skills/${encodeURIComponent(skillName)}`,
    );
    return NextResponse.json(pack);
  });
}
