import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { HybridSearchResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/**
 * GET ?q=&limit=&k= → RRF-fused hybrid search (apps/api retrieval): the keyword leg
 * (ts_rank_cd) and the semantic leg (BGE-M3 cosine similarity) combined with reciprocal rank
 * fusion, `fused_score = sum 1 / (k + rank)`, k = 60 by default. Each item carries its
 * per-leg ranks, so the UI can show why a chunk ranked where it did.
 */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const url = new URL(request.url);
    const q = url.searchParams.get("q") ?? "";
    if (q.trim().length === 0) {
      return NextResponse.json([]);
    }
    const limit = Number(url.searchParams.get("limit") ?? 20);
    const k = Number(url.searchParams.get("k") ?? 60);
    const results = await apiFetch<HybridSearchResult[]>(
      persona,
      `/v1/engagements/${engagementId}/search/hybrid`,
      {
        searchParams: {
          q,
          limit: Number.isFinite(limit) && limit > 0 ? limit : 20,
          k: Number.isFinite(k) && k > 0 ? k : 60,
        },
      },
    );
    return NextResponse.json(results);
  });
}
