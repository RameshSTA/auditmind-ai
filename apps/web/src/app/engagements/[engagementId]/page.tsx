import { redirect } from "next/navigation";

import { apiFetch } from "@/server/api-client";
import { getSessionPersona } from "@/server/session";
import { firstName, formatWelcomeDate } from "@/lib/login-flow";
import { EvidencePanel } from "@/components/EvidencePanel";
import { WorkspaceHome } from "@/components/WorkspaceHome";
import { WorkspaceShell } from "@/components/WorkspaceShell";

/**
 * Workspace home: the first thing a signed-in user sees. "Welcome back,
 * {first name}" with today's date and the suggested next steps, then the
 * evidence surface below — inside the workspace shell (engagement switcher,
 * tabs, Ray pane), so the home is the workspace, not a page in front of it.
 */
export default async function EngagementHomePage({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const persona = await getSessionPersona();
  if (!persona) redirect("/login");
  const { engagementId } = await params;

  // Same direct lookup the engagement layout uses for its breadcrumb — falls
  // back to the bare id only if the lookup itself fails, never a placeholder.
  const engagement = await apiFetch<{ name: string }>(
    persona,
    `/v1/engagements/${engagementId}`,
  ).catch(() => null);

  return (
    <WorkspaceShell engagementId={engagementId}>
      <WorkspaceHome
        firstName={firstName(persona.displayName)}
        dateLabel={formatWelcomeDate()}
        engagementId={engagementId}
        engagementName={engagement ? engagement.name : `${engagementId.slice(0, 8)}…`}
      />
      <div className="mt-10">
        <EvidencePanel engagementId={engagementId} />
      </div>
    </WorkspaceShell>
  );
}
