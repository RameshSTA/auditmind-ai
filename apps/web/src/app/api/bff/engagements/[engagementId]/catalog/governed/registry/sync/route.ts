import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → import the owning registries into the catalog as assets (apps/api catalog/governed). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const result = await apiFetch<Record<string, unknown>>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/registry/sync`,
      { method: "POST", body: {} },
    );
    return NextResponse.json(result);
  });
}
