import { redirect } from "next/navigation";

import { LoginForm } from "@/components/LoginForm";
import { Logo } from "@/components/Logo";
import { DEV_PERSONAS } from "@/server/dev-auth";
import { getSessionPersona } from "@/server/session";

/**
 * Log in — a very light grey screen, the rising-chevrons mark and lowercase "Evidline"
 * wordmark centred at the top, and the white card below it. Signing in here verifies email +
 * password against `identity.credentials` (real bcrypt hashes); creating an account writes a
 * real `identity.users` + `identity.credentials` row and auto-joins the demo engagement with
 * the role chosen below. See `api/auth/login` and `api/auth/register` for the server side of
 * both calls. Passkey sign-in and authenticator-app second factor go through the same API
 * (`api/auth/passkeys/*`, `api/auth/mfa`); Google/Microsoft sign-in is available only when the
 * deployment reports that provider as configured (`api/auth/sso/providers`) — otherwise those
 * buttons stay disabled with a plain note (see LoginForm).
 *
 * The seeded demo personas (scripts/seed_dev.py) are still reachable — through
 * this same real form, with a real (published) password — not a separate
 * shortcut mechanism.
 */
export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ intent?: string }>;
}) {
  const existing = await getSessionPersona();
  if (existing) redirect("/engagements");
  const { intent } = await searchParams;

  // The published demo logins exist only where seed_dev.py has run (local dev). On a real
  // deployment they would be a dead end at best and a known password at worst, so the box is
  // offered only in dev-auth mode or when an operator opts in with AUDITMIND_SHOW_DEMO_ACCOUNTS=1.
  const showDemoAccounts =
    process.env.AUDITMIND_DEV_AUTH === "1" || process.env.AUDITMIND_SHOW_DEMO_ACCOUNTS === "1";
  const demoEmails = showDemoAccounts
    ? DEV_PERSONAS.filter((p) => p.id !== "outsider").map((p) => `${p.subject}@example.dev`)
    : [];

  return (
    <div className="login-screen-inner">
      <div className="login-brand">
        <Logo size={44} />
      </div>
      <LoginForm
        initialMode={intent === "create" ? "create" : "signin"}
        demoEmails={demoEmails}
        demoPassword="AuditMind!Demo2026"
      />
    </div>
  );
}
