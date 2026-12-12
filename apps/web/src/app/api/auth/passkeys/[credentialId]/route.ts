/** DELETE → removes one passkey (the API refuses when it is the only sign-in method). */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ credentialId: string }>;
}

export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { credentialId } = await context.params;
    await apiFetch<unknown>(persona, `/v1/auth/passkeys/${encodeURIComponent(credentialId)}`, {
      method: "DELETE",
    });
    return NextResponse.json({ removed: true });
  });
}
