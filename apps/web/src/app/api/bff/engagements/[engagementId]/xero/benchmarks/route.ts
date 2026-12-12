import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { AcfeBenchmark } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → the Wave 8 ACFE benchmarking view for one engagement. Industry,
 *  size band, annual revenue and employee count pass through as query
 *  parameters; the API validates them (unknown size band → 422) and labels
 *  every derived number with the ACFE caveat — a benchmark, never a
 *  prediction for this client. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const query = new URL(request.url).searchParams;
    const upstream = new URLSearchParams();
    for (const key of ["industry", "size_band", "annual_revenue_usd", "employees"]) {
      const value = query.get(key);
      if (value !== null) upstream.set(key, value);
    }
    const suffix = upstream.size > 0 ? `?${upstream.toString()}` : "";
    const benchmark = await apiFetch<AcfeBenchmark>(
      persona,
      `/v1/engagements/${engagementId}/xero/benchmarks${suffix}`,
    );
    return NextResponse.json(benchmark);
  });
}
