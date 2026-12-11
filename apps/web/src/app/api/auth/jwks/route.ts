/**
 * Publishes the BFF's access-token public key(s) as a JWKS document.
 *
 * The FastAPI API and the agent orchestrator fetch this (over the internal network) through their
 * `*_ENTRA_JWKS_URI` setting — the same mechanism they use for Entra's real key set. Public keys
 * only: the private exponent is never exported. 404 when no signing key is configured.
 */
import { NextResponse } from "next/server";

import { getPublicJwks } from "@/server/access-token";

export const dynamic = "force-dynamic";

export async function GET() {
  const jwks = await getPublicJwks();
  if (!jwks) return new NextResponse("Not found", { status: 404 });
  return NextResponse.json(jwks, { headers: { "cache-control": "public, max-age=300" } });
}
