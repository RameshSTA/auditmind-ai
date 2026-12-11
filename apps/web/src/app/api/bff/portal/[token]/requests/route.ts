import { portalFetch } from "@/app/api/bff/portal/portalFetch";
import type { PbcPortalView } from "@/lib/types";

interface RouteContext {
  params: Promise<{ token: string }>;
}

/**
 * GET → the client's own items only, gated by the magic-link token alone.
 * No session: the token is the credential.
 */
export function GET(_request: Request, context: RouteContext) {
  return (async () => {
    const { token } = await context.params;
    return portalFetch<PbcPortalView>(`/v1/pbc/portal/${encodeURIComponent(token)}/requests`);
  })();
}
