import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustReportRequest } from "@/lib/types";

/** GET → admin-only list of the recorded SOC 2 report requests. */
export function GET() {
  return withSession(async (persona) => {
    const requests = await apiFetch<TrustReportRequest[]>(
      persona,
      "/v1/trust/report-requests",
    );
    return NextResponse.json(requests);
  });
}

/** POST → record a request for the SOC 2 report under NDA. */
export function POST(request: Request) {
  return withSession(async (persona) => {
    const body = (await request.json()) as unknown;
    const created = await apiFetch<TrustReportRequest>(
      persona,
      "/v1/trust/report-requests",
      { method: "POST", body },
    );
    return NextResponse.json(created);
  });
}
