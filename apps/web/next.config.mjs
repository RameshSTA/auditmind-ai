/**
 * Next.js configuration.
 *
 * `reactStrictMode` stays on — it surfaces accidental side effects in effects/renders during dev,
 * the same "catch it in development, not in front of an auditor" posture the backend takes with
 * mypy --strict and RLS-proven-not-assumed.
 *
 * There is deliberately no rewrites()/proxy to the FastAPI API here: every browser-visible call
 * goes through this app's own Route Handlers under /api/* (the BFF), which attach the bearer token
 * server-side. The browser never learns the API's address or holds a token.
 * The API base URL is read from AUDITMIND_API_BASE_URL at request time in the BFF only.
 *
 * @type {import('next').NextConfig}
 */
const nextConfig = {
  reactStrictMode: true,
  // Phase 6: standalone output so the Docker image ships only the compiled
  // server (apps/web/Dockerfile runtime stage copies `.next/standalone`).
  output: "standalone",
};

export default nextConfig;
