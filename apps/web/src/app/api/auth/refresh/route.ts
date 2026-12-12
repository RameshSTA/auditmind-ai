/**
 * Rotates the session: presents the refresh token from the httpOnly cookie to the API, which
 * revokes it and issues a fresh one in the same family (reuse of an already-rotated token
 * revokes the whole family server-side). The BFF session cookie is re-established from the
 * rotated identity.
 */
import { NextResponse } from "next/server";

import { ApiError, publicApiFetch } from "@/server/api-client";
import type { AuthIdentity } from "@/lib/types";
import { clearRefreshToken, getRefreshToken, setSessionFromIdentity } from "@/server/session";

export async function POST() {
  const refreshToken = await getRefreshToken();
  if (!refreshToken) {
    return NextResponse.json(
      { title: "Not signed in", status: 401, detail: "No refresh token." },
      { status: 401 },
    );
  }

  try {
    const identity = await publicApiFetch<AuthIdentity>("/v1/auth/refresh", {
      refresh_token: refreshToken,
    });
    await setSessionFromIdentity(identity);
    return NextResponse.json({ ok: true });
  } catch (error) {
    await clearRefreshToken();
    if (error instanceof ApiError) {
      return NextResponse.json(
        error.problem ?? { title: "Refresh failed", status: error.status, detail: error.message },
        { status: error.status },
      );
    }
    return NextResponse.json(
      { title: "Upstream unavailable", status: 502, detail: "Could not reach the API." },
      { status: 502 },
    );
  }
}
