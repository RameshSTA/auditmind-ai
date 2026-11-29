import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { SearchResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * GET ?q=&mode=keyword|semantic|hybrid → search an engagement's evidence.
 * Routes to the API's keyword leg (/search), vector leg (/search/semantic), or the
 * RRF-fused hybrid endpoint (/search/hybrid) by `mode`. Hybrid is the default — a
 * missing or unrecognised mode searches both legs at once rather than silently
 * falling back to keyword-only, so a caller that does not ask for one leg gets the
 * best-ranked evidence from both.
 */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const url = new URL(request.url);
    const q = url.searchParams.get("q") ?? "";
    const requested = url.searchParams.get("mode");
    const mode =
      requested === "keyword" || requested === "semantic" ? requested : "hybrid";
    if (q.trim().length === 0) {
      return NextResponse.json([]);
    }
    const path =
      mode === "semantic"
        ? `/v1/engagements/${engagementId}/search/semantic`
        : mode === "keyword"
          ? `/v1/engagements/${engagementId}/search`
          : `/v1/engagements/${engagementId}/search/hybrid`;
    const results = await apiFetch<SearchResult[]>(persona, path, {
      searchParams: { q, limit: 20 },
    });
    return NextResponse.json(results);
  });
}
