import { NextResponse } from "next/server";

import { apiFetchBinary } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → one template run as a CSV download. Streams the upstream response
 * straight through rather than buffering it into a JS string. */
export function GET(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const { searchParams } = new URL(request.url);
    const upstreamParams = new URLSearchParams();
    const templateKey = searchParams.get("template_key");
    const params = searchParams.get("params");
    if (templateKey) upstreamParams.set("template_key", templateKey);
    if (params) upstreamParams.set("params", params);
    const upstream = await apiFetchBinary(
      persona,
      `/v1/engagements/${engagementId}/query/export?${upstreamParams.toString()}`,
    );
    return new NextResponse(upstream.body, {
      status: 200,
      headers: {
        "content-type": upstream.headers.get("content-type") ?? "text/csv",
        "content-disposition":
          upstream.headers.get("content-disposition") ?? "attachment",
      },
    });
  });
}
