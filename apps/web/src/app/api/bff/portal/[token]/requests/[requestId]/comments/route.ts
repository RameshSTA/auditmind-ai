import { portalFetch } from "@/app/api/bff/portal/portalFetch";
import type { PbcComment } from "@/lib/types";

interface RouteContext {
  params: Promise<{ token: string; requestId: string }>;
}

/** GET → the request's comment thread (the client's own request only). */
export function GET(_request: Request, context: RouteContext) {
  return (async () => {
    const { token, requestId } = await context.params;
    return portalFetch<{ comments: PbcComment[] }>(
      `/v1/pbc/portal/${encodeURIComponent(token)}/requests/${encodeURIComponent(requestId)}/comments`,
    );
  })();
}

/** POST → the client adds a comment to their own request. */
export function POST(request: Request, context: RouteContext) {
  return (async () => {
    const { token, requestId } = await context.params;
    const body = (await request.json()) as unknown;
    return portalFetch<PbcComment>(
      `/v1/pbc/portal/${encodeURIComponent(token)}/requests/${encodeURIComponent(requestId)}/comments`,
      {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      },
    );
  })();
}
