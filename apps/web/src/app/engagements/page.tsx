import { redirect } from "next/navigation";

import { getSessionPersona } from "@/server/session";
import { EngagementList } from "@/components/EngagementList";
import { HomePrompt } from "@/components/HomePrompt";
import { PortfolioDashboard } from "@/components/PortfolioDashboard";

/** Home: a Gemini-style "ask anything" entry point first, then the caller's engagement workspaces,
 * then the portfolio roll-up as supporting context. Server-guards the session first. */
export default async function EngagementsPage() {
  const persona = await getSessionPersona();
  if (!persona) redirect("/login");
  const firstName = persona.displayName.trim().split(/\s+/)[0] || persona.displayName;

  return (
    <div>
      <HomePrompt firstName={firstName} />

      <h2 className="mb-1 mt-12">Your engagements</h2>
      <p className="lede mb-4">
        Evidence, findings, risk &amp; fraud detection, reports and the AI Copilot all live inside
        an engagement.
      </p>
      <EngagementList />

      <h2 className="mb-1 mt-12">Portfolio at a glance</h2>
      <p className="lede mb-4">
        A real-time roll-up across every engagement above — nothing here is cached or estimated.
      </p>
      <PortfolioDashboard />
    </div>
  );
}
