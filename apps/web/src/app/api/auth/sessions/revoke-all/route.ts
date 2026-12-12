/** POST → revokes every session for the user (signs every device out, including this one —
 * the caller should redirect to /login afterwards). */
import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";

export function POST() {
  return withSession(async (persona) => {
    await apiFetch<unknown>(persona, "/v1/me/sessions/revoke-all", {
      method: "POST",
      body: {},
    });
    return NextResponse.json({ revoked_all: true });
  });
}
