import { NextResponse } from "next/server";

import { agentApiFetch } from "@/server/agent-api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ alias: string }>;
}

/** GET → which version serves an alias right now (champion, or the canary challenger
 * when `traffic_key` lands in its bucket). */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { alias } = await context.params;
    const trafficKey = new URL(request.url).searchParams.get("traffic_key") ?? "";
    const resolved = await agentApiFetch<Record<string, unknown>>(
      persona,
      `/v1/models/${alias}/resolve?traffic_key=${encodeURIComponent(trafficKey)}`,
    );
    return NextResponse.json(resolved);
  });
}
