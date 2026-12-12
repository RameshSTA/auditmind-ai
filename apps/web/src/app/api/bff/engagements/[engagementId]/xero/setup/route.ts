import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { XeroSetup } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the Xero setup checklist (what is configured here vs what the operator must create in the developer portal). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const setup = await apiFetch<XeroSetup>(
      persona,
      `/v1/engagements/${engagementId}/xero/setup`,
    );
    return NextResponse.json(setup);
  });
}
