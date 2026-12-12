import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SupportedFormats } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the formats the unified ingestion path accepts (Wave A). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const formats = await apiFetch<SupportedFormats>(
      persona,
      `/v1/engagements/${engagementId}/ingestion/supported-formats`,
    );
    return NextResponse.json(formats);
  });
}
