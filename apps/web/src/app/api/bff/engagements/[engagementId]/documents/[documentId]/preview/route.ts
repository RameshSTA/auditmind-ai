import { NextResponse } from "next/server";

import { apiFetchBinary } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string; documentId: string }>;
}

/** GET → the thumbnail or preview PNG for one image document (Wave A).
 * `?kind=thumbnail` (320px) or `?kind=preview` (1280px, default). Streams
 * the upstream bytes straight through, like the report PDF route. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, documentId } = await context.params;
    const kind = new URL(request.url).searchParams.get("kind") ?? "preview";
    const upstream = await apiFetchBinary(
      persona,
      `/v1/engagements/${engagementId}/documents/${documentId}/preview?kind=${encodeURIComponent(kind)}`,
    );
    return new NextResponse(upstream.body, {
      status: 200,
      headers: { "content-type": "image/png", "cache-control": "no-store" },
    });
  });
}
