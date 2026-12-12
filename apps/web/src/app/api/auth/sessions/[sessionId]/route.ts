/** DELETE → revokes one session (signs that device out). */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

interface RouteContext {
  params: Promise<{ sessionId: string }>;
}

export function DELETE(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { sessionId } = await context.params;
    await apiFetch<unknown>(persona, `/v1/me/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    });
    return NextResponse.json({ revoked: true });
  });
}
