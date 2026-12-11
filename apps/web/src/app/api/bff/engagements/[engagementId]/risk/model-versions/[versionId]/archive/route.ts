import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelVersion } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; versionId: string }>;
}

/** POST → archives a version (it can no longer be promoted; the active version cannot be archived). */
export function POST(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, versionId } = await context.params;
    const version = await apiFetch<ModelVersion>(
      persona,
      `/v1/engagements/${engagementId}/risk/model-versions/${versionId}/archive`,
      { method: "POST" },
    );
    return NextResponse.json(version);
  });
}
