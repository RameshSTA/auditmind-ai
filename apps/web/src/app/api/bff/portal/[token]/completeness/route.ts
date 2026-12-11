import { portalFetch } from "@/app/api/bff/portal/portalFetch";
import type { PbcCompleteness } from "@/lib/types";

interface RouteContext {
  params: Promise<{ token: string }>;
}

/** GET → the client's own completeness, gated by the magic-link token alone. */
export function GET(_request: Request, context: RouteContext) {
  return (async () => {
    const { token } = await context.params;
    return portalFetch<PbcCompleteness>(
      `/v1/pbc/portal/${encodeURIComponent(token)}/completeness`,
    );
  })();
}
