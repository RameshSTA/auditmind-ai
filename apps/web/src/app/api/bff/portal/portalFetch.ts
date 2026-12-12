import { NextResponse } from "next/server";

/**
 * The portal BFF's door to the FastAPI API — no session, no persona: the
 * magic-link token *is* the credential, exactly like the public shared
 * dashboards route. A 404 from the API (unknown / expired / revoked token)
 * stays a 404 here, never a redirect to login — there is no account to log
 * in with for a magic link.
 */
const API_BASE_URL = process.env.AUDITMIND_API_BASE_URL ?? "http://localhost:8000";

export async function portalFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<NextResponse> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: { Accept: "application/json", ...(init.headers ?? {}) },
    cache: "no-store",
  });
  const body = (await response.json().catch(() => null)) as T | null;
  if (!response.ok) {
    return NextResponse.json(
      body ?? { title: "Portal unavailable", status: response.status },
      { status: response.status === 404 ? 404 : 502 },
    );
  }
  return NextResponse.json(body);
}
