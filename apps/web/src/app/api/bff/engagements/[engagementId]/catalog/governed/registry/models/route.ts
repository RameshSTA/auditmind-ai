import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RegistryModel } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the unified model registry: LLM versions + fraud ensemble (apps/api catalog/governed). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const models = await apiFetch<RegistryModel[]>(
      persona,
      `/v1/engagements/${engagementId}/catalog/governed/registry/models`,
    );
    return NextResponse.json(models);
  });
}
