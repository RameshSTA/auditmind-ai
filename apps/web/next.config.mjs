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
const SECURITY_HEADERS = [
  // Clickjacking: nothing may frame the app (frame-ancestors is the modern form, X-Frame-Options
  // the legacy fallback). base-uri/form-action/object-src close the common injection pivots.
  {
    key: "Content-Security-Policy",
    value: "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'",
  },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
  {
    key: "Permissions-Policy",
    value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
  },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
];

const nextConfig = {
  reactStrictMode: true,
  // Do not advertise the framework/version to scanners.
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: SECURITY_HEADERS }];
  },
  // Phase 6: standalone output so the Docker image ships only the compiled
  // server (apps/web/Dockerfile runtime stage copies `.next/standalone`).
  output: "standalone",
};

export default nextConfig;
