import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { RetentionSetting } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the engagement's audit-trail retention setting (persisted value, or the 7-year default).
 * PUT → set it (1–10 years; Compliance Manager / CAE only). The setting is persisted and records
 * who changed it; it does not itself delete anything (no retention enforcement job exists yet). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const setting = await apiFetch<RetentionSetting>(
      persona,
      `/v1/engagements/${engagementId}/audit-trail/retention`,
    );
    return NextResponse.json(setting);
  });
}

export function PUT(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const body = (await request.json()) as { retain_years: number };
    const setting = await apiFetch<RetentionSetting>(
      persona,
      `/v1/engagements/${engagementId}/audit-trail/retention`,
      { method: "PUT", body },
    );
    return NextResponse.json(setting);
  });
}
