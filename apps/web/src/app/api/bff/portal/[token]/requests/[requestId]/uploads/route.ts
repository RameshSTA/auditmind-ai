import { portalFetch } from "@/app/api/bff/portal/portalFetch";
import type { PbcUpload } from "@/lib/types";

interface RouteContext {
  params: Promise<{ token: string; requestId: string }>;
}

/** GET → all versions of the client's own uploads for the request. */
export function GET(_request: Request, context: RouteContext) {
  return (async () => {
    const { token, requestId } = await context.params;
    return portalFetch<{ uploads: PbcUpload[] }>(
      `/v1/pbc/portal/${encodeURIComponent(token)}/requests/${encodeURIComponent(requestId)}/uploads`,
    );
  })();
}
