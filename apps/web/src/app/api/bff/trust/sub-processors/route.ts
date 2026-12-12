import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TrustSubProcessors } from "@/lib/types";

/** GET → every sub-processor that receives customer data. */
export function GET() {
  return withSession(async (persona) => {
    const result = await apiFetch<TrustSubProcessors>(
      persona,
      "/v1/trust/sub-processors",
    );
    return NextResponse.json(result);
  });
}
