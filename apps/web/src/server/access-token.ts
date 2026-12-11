/**
 * Access tokens the BFF presents to the FastAPI API and the agent orchestrator.
 *
 * Two modes, one function (`mintAccessToken`):
 *
 *  - **Development** (`AUDITMIND_DEV_AUTH=1`, `NODE_ENV=development`): the throwaway dev keypair in
 *    `dev-auth.ts`, exactly as before.
 *  - **Production**: the BFF signs short-lived RS256 tokens with its OWN private key
 *    (`AUDITMIND_BFF_SIGNING_KEY`, PKCS#8 PEM, supplied as a secret) and publishes the matching
 *    public key at `/api/auth/jwks`. The API and agent are pointed at that JWKS via their
 *    `*_ENTRA_JWKS_URI` / `*_ISSUER` / `*_CLIENT_ID` settings, so they validate these tokens with
 *    the same code path they use for Entra — signature, issuer, audience, expiry.
 *
 * Who the caller *is* comes only from the signed session (see `session.ts`): a token is minted
 * only for an identity the API itself authenticated at sign-in (password + MFA / passkey / SSO),
 * and the private key never leaves this server process. What the caller may *do* stays entirely the
 * API's job (engagement RBAC + Postgres row-level security).
 */
import { createPublicKey } from "node:crypto";

import { SignJWT, calculateJwkThumbprint, exportJWK, importPKCS8, type JWK, type KeyLike } from "jose";

import { DEV_JWKS, mintDevToken, type DevPersona } from "@/server/dev-auth";

/** Token lifetime in production. Short on purpose: a fresh token is minted per outbound call. */
const PROD_TOKEN_TTL = "10m";
const PROD_TENANT = "auditmind";

export const DEFAULT_BFF_ISSUER = "auditmind-bff";
export const DEFAULT_BFF_AUDIENCE = "auditmind-api";

export interface BffTokenConfig {
  readonly privateKeyPem: string;
  readonly issuer: string;
  readonly audience: string;
}

/** PEM values pasted into env files / secret stores often carry literal `\n` sequences. */
function normalisePem(value: string): string {
  return value.includes("\\n") ? value.replace(/\\n/g, "\n") : value;
}

/** Reads the production signing configuration; `null` when no key is configured. */
export function readBffTokenConfig(env: NodeJS.ProcessEnv = process.env): BffTokenConfig | null {
  const raw = env.AUDITMIND_BFF_SIGNING_KEY?.trim();
  if (!raw) return null;
  return {
    privateKeyPem: normalisePem(raw),
    issuer: env.AUDITMIND_BFF_ISSUER?.trim() || DEFAULT_BFF_ISSUER,
    audience: env.AUDITMIND_BFF_AUDIENCE?.trim() || DEFAULT_BFF_AUDIENCE,
  };
}

interface LoadedKey {
  readonly key: KeyLike;
  readonly publicJwk: JWK;
  readonly kid: string;
}

const keyCache = new Map<string, Promise<LoadedKey>>();

/** Imports the signing key once per distinct PEM and derives its public JWK + a stable `kid`. */
function loadKey(pem: string): Promise<LoadedKey> {
  let loaded = keyCache.get(pem);
  if (!loaded) {
    loaded = (async () => {
      const key = await importPKCS8(pem, "RS256");
      // Derive the PUBLIC half from the private PEM — the private exponent is never exported.
      const publicJwk = await exportJWK(createPublicKey(pem));
      const kid = await calculateJwkThumbprint(publicJwk);
      return { key, publicJwk: { ...publicJwk, kid, alg: "RS256", use: "sig" }, kid };
    })();
    keyCache.set(pem, loaded);
  }
  return loaded;
}

export async function mintAccessToken(persona: DevPersona): Promise<string> {
  if (process.env.AUDITMIND_DEV_AUTH === "1") {
    return mintDevToken(persona);
  }
  const config = readBffTokenConfig();
  if (!config) {
    throw new Error(
      "AUDITMIND_BFF_SIGNING_KEY is not set: the BFF has no key to sign API access tokens with.",
    );
  }
  const { key, kid } = await loadKey(config.privateKeyPem);
  return new SignJWT({ roles: [...persona.tokenRoles], tid: PROD_TENANT })
    .setProtectedHeader({ alg: "RS256", kid })
    .setSubject(persona.subject)
    .setAudience(config.audience)
    .setIssuer(config.issuer)
    .setIssuedAt()
    .setExpirationTime(PROD_TOKEN_TTL)
    .sign(key);
}

/** The public key set the API/agent fetch to validate BFF tokens; `null` when none is available. */
export async function getPublicJwks(): Promise<{ keys: JWK[] } | null> {
  if (process.env.AUDITMIND_DEV_AUTH === "1") {
    return DEV_JWKS as unknown as { keys: JWK[] };
  }
  const config = readBffTokenConfig();
  if (!config) return null;
  const { publicJwk } = await loadKey(config.privateKeyPem);
  return { keys: [publicJwk] };
}

/**
 * Startup guard for production: the process refuses to boot without a usable signing key and a
 * strong session secret, rather than starting up and failing (or worse, degrading) at the first
 * request. Pure over its inputs so it is unit-testable.
 */
export async function assertProductionAuthConfigured(env: NodeJS.ProcessEnv): Promise<void> {
  if (env.NODE_ENV !== "production") return;
  const secret = env.AUDITMIND_SESSION_SECRET ?? "";
  if (secret.length < 32) {
    throw new Error(
      "AUDITMIND_SESSION_SECRET must be set to at least 32 characters in production " +
        "(it signs the session cookie). Generate one with: openssl rand -base64 48",
    );
  }
  const config = readBffTokenConfig(env);
  if (!config) {
    throw new Error(
      "AUDITMIND_BFF_SIGNING_KEY must be set in production (RSA private key, PKCS#8 PEM). " +
        "Generate one with: openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072",
    );
  }
  try {
    await loadKey(config.privateKeyPem);
  } catch (cause) {
    throw new Error(
      "AUDITMIND_BFF_SIGNING_KEY is not a valid RSA PKCS#8 PEM private key.",
      { cause },
    );
  }
}
