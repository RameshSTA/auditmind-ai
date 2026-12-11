/**
 * The client portal view (Wave 3).
 *
 * No session, no login, no app shell actions — the magic-link token in the
 * URL is the only credential. An unknown, expired, or revoked token renders
 * a plain "link is not valid" panel, never a login redirect: there is no
 * account to log in with for a magic link.
 */
import { ClientPortalPanel } from "@/components/ClientPortalPanel";

export default async function ClientPortalPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;
  return (
    <main>
      <ClientPortalPanel token={token} />
    </main>
  );
}
