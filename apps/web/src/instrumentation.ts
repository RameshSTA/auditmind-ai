/**
 * Next.js server startup hook (Phase 0): runs once when the server starts,
 * before any route serves traffic. Its only job is the dev-auth startup
 * guard — if `AUDITMIND_DEV_AUTH=1` is set outside local dev, the process
 * refuses to start rather than silently minting throwaway tokens in a real
 * deployment. See `server/dev-auth.ts` (`assertDevAuthAllowedHere`) for the
 * rule itself; this file is only the wiring that runs it at startup.
 */
import { assertDevAuthAllowedHere } from "@/server/dev-auth";

export async function register(): Promise<void> {
  assertDevAuthAllowedHere(process.env.AUDITMIND_DEV_AUTH, process.env.NODE_ENV);
  // Production must boot with a signing key and a strong session secret, or not at all. Loaded
  // lazily and only on the Node runtime: it uses node:crypto, which the edge bundle does not have.
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { assertProductionAuthConfigured } = await import("@/server/access-token");
    await assertProductionAuthConfigured(process.env);
  }
}
