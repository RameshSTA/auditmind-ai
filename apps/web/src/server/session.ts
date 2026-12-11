/**
 * Server-side session.
 *
 * The browser holds ONLY an httpOnly, SameSite cookie; it never holds a bearer token. In the
 * real design the cookie keys into a server-side session store
 * holding Entra tokens. Here the cookie holds the resolved identity's claims (subject, display
 * name, roles) inside a SIGNED token (HS256) — never an access token, never readable by client JS
 * (it's httpOnly), and unforgeable without the server-side secret. The bearer token is minted
 * fresh, server-side, per outbound API call (see `api-client.ts` / `access-token.ts`). Swapping this dev stand-in for the real OIDC BFF later is a change confined to
 * this file and `dev-auth.ts`; nothing in the UI reads the cookie.
 *
 * Storing the identity itself (not just a lookup key into a fixed persona list) is what lets this
 * same session mechanism serve both the seeded demo accounts and real self-service signups: a
 * freshly-registered user isn't in any fixed list to look up by id.
 */
import { cookies } from "next/headers";
import { SignJWT, jwtVerify } from "jose";

import type { DevPersona } from "@/server/dev-auth";
import type { AuthIdentity } from "@/lib/types";

const SESSION_COOKIE = "auditmind_session";
/** The API refresh token for the current session — httpOnly, never readable by client JS.
 * The BFF presents it to `POST /v1/auth/refresh` to rotate the session. */
const REFRESH_COOKIE = "auditmind_refresh";
/** The server-side SSO challenge id for the OIDC flow in progress (10 minutes, the same
 * lifetime as the API's challenge row). */
const SSO_COOKIE = "auditmind_sso";

const SESSION_ISSUER = "auditmind-bff-session";
const SESSION_TTL_SECONDS = 60 * 60 * 8;
/** Used only outside production, so local dev and tests need no setup. */
const DEV_SESSION_SECRET = "auditmind-dev-session-secret-NOT-FOR-PRODUCTION-use-0123456789";

/**
 * The HMAC key that signs the session cookie. In production `AUDITMIND_SESSION_SECRET` (>= 32
 * chars) is mandatory — the startup guard refuses to boot without it, and this throws rather than
 * ever falling back to the well-known dev key.
 */
function sessionKey(): Uint8Array {
  const secret = process.env.AUDITMIND_SESSION_SECRET;
  if (secret && secret.length >= 32) return new TextEncoder().encode(secret);
  if (process.env.NODE_ENV === "production") {
    throw new Error("AUDITMIND_SESSION_SECRET is not set (>= 32 characters required in production).");
  }
  return new TextEncoder().encode(DEV_SESSION_SECRET);
}

function isPersona(value: unknown): value is DevPersona {
  if (typeof value !== "object" || value === null) return false;
  const p = value as Partial<DevPersona>;
  return (
    typeof p.subject === "string" &&
    p.subject.length > 0 &&
    typeof p.displayName === "string" &&
    p.displayName.length > 0 &&
    Array.isArray(p.tokenRoles) &&
    p.tokenRoles.every((r) => typeof r === "string")
  );
}

/**
 * The signed-in identity, or null. The cookie is a signed token (HS256), so a forged or tampered
 * cookie — e.g. one hand-edited to claim another subject or an elevated role — fails verification
 * and is treated as "not signed in". Identity is never read from an unverified cookie.
 */
export async function getSessionPersona(): Promise<DevPersona | null> {
  const store = await cookies();
  const value = store.get(SESSION_COOKIE)?.value;
  if (!value) return null;
  try {
    const { payload } = await jwtVerify(value, sessionKey(), {
      algorithms: ["HS256"],
      issuer: SESSION_ISSUER,
    });
    return isPersona(payload.persona) ? payload.persona : null;
  } catch {
    return null;
  }
}

export async function setSessionPersona(persona: DevPersona): Promise<void> {
  const token = await new SignJWT({ persona: { ...persona } })
    .setProtectedHeader({ alg: "HS256" })
    .setIssuer(SESSION_ISSUER)
    .setIssuedAt()
    .setExpirationTime(`${SESSION_TTL_SECONDS}s`)
    .sign(sessionKey());
  const store = await cookies();
  store.set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: SESSION_TTL_SECONDS,
  });
}

export async function clearSession(): Promise<void> {
  const store = await cookies();
  store.delete(SESSION_COOKIE);
  store.delete(REFRESH_COOKIE);
}

/**
 * Turns a completed API sign-in (password, passkey, MFA completion, or SSO callback) into the
 * BFF session: the persona cookie the UI reads, plus the refresh token the BFF rotates later.
 * The refresh token is stored httpOnly and never returned to the browser.
 */
export async function setSessionFromIdentity(identity: AuthIdentity): Promise<void> {
  await setSessionPersona({
    id: identity.subject,
    label: identity.display_name,
    subject: identity.subject,
    displayName: identity.display_name,
    tokenRoles: identity.role ? [identity.role] : [],
    note: identity.role ? `${identity.role} — ${identity.email}` : identity.email,
  });
  if (identity.refresh_token) {
    const store = await cookies();
    store.set(REFRESH_COOKIE, identity.refresh_token, {
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production",
      path: "/",
      maxAge: 60 * 60 * 24 * 30,
    });
  }
}

export async function getRefreshToken(): Promise<string | null> {
  const store = await cookies();
  return store.get(REFRESH_COOKIE)?.value ?? null;
}

export async function clearRefreshToken(): Promise<void> {
  const store = await cookies();
  store.delete(REFRESH_COOKIE);
}

export async function setSsoChallenge(challengeId: string, provider: string): Promise<void> {
  const store = await cookies();
  store.set(SSO_COOKIE, JSON.stringify({ challenge_id: challengeId, provider }), {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 10,
  });
}

export async function getSsoChallenge(): Promise<{
  challenge_id: string;
  provider: string;
} | null> {
  const store = await cookies();
  const value = store.get(SSO_COOKIE)?.value;
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as { challenge_id?: unknown; provider?: unknown };
    if (typeof parsed.challenge_id !== "string" || typeof parsed.provider !== "string") {
      return null;
    }
    return { challenge_id: parsed.challenge_id, provider: parsed.provider };
  } catch {
    return null;
  }
}

export async function clearSsoChallenge(): Promise<void> {
  const store = await cookies();
  store.delete(SSO_COOKIE);
}
