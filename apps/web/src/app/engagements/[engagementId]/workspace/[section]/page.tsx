import { notFound } from "next/navigation";

import { CatalogPanel } from "@/components/CatalogPanel";
import { parseCatalogTab } from "@/lib/catalog-tab";
import { DashboardsPanel } from "@/components/DashboardsPanel";
import { EvidencePanel } from "@/components/EvidencePanel";
import { GovernancePanel } from "@/components/GovernancePanel";
import { InvestigationsPanel } from "@/components/InvestigationsPanel";
import { ModelsPanel } from "@/components/ModelsPanel";
import { MonitoringPanel } from "@/components/MonitoringPanel";
import { PipelinesPanel } from "@/components/PipelinesPanel";
import { SearchWorkspacePanel } from "@/components/SearchWorkspacePanel";
import { parseSearchTab } from "@/lib/search-tab";
import { WorkspaceShell } from "@/components/WorkspaceShell";
import { parseGovernanceTab, type GovernanceTab } from "@/lib/governance";
import { WORKSPACE_SECTIONS, type WorkspaceSectionKey } from "@/lib/workspace";

/**
 * Workspace section route (Phase 1): `/engagements/[id]/workspace/[section]`.
 *
 * Tabs are routes — each of the 9 sections is its own URL, and the
 * `WorkspaceShell` renders the tab strip, the engagement switcher, and the
 * resizable Ray pane around the section's content. Content is always an
 * existing, working panel reused as tab content — no section renders a
 * placeholder: Search is the evidence surface plus the Phase 3 query editor
 * and notebooks, Models is the Phase 4 prompts/evals/registry panel (the old
 * evaluation surface is its Evals tab), Dashboards is the Phase 4 configurable
 * dashboards panel, and Governance is the Phase 5 audit-trail browser,
 * sign-off queue, report approvals, access reviews, and membership
 * management. Catalog and Pipelines got their own panels in Phase 2.
 */
function sectionPanel(
  key: WorkspaceSectionKey,
  engagementId: string,
  initialTab?: GovernanceTab,
  initialSearchTab?: string,
  initialCatalogTab?: string,
  initialGovernedTab?: string,
): React.ReactNode {
  switch (key) {
    case "workspace":
      return <EvidencePanel engagementId={engagementId} />;
    case "search":
      return (
        <SearchWorkspacePanel
          engagementId={engagementId}
          initialTab={parseSearchTab(initialSearchTab)}
        />
      );
    case "catalog":
      return (
        <CatalogPanel
          engagementId={engagementId}
          initialTab={parseCatalogTab(initialCatalogTab)}
          initialGovernedTab={initialGovernedTab}
        />
      );
    case "investigations":
      return <InvestigationsPanel engagementId={engagementId} />;
    case "pipelines":
      return <PipelinesPanel engagementId={engagementId} />;
    case "models":
      // Model registry, experiments and serving are behind the experimental flag, which must
      // match AUDITMIND_EXPERIMENTAL_FEATURES_ENABLED on the API. Off by default.
      if (process.env.AUDITMIND_EXPERIMENTAL_FEATURES !== "1") {
        return (
          <section className="p-6 text-sm text-neutral-600">
            <h2 className="mb-2 text-base font-medium text-neutral-900">Models are switched off</h2>
            <p>
              Model registry, experiments and serving endpoints are experimental. Set
              AUDITMIND_EXPERIMENTAL_FEATURES=1 on the web app and
              AUDITMIND_EXPERIMENTAL_FEATURES_ENABLED=true on the API to turn them on.
            </p>
          </section>
        );
      }
      return <ModelsPanel engagementId={engagementId} />;
    case "dashboards":
      return <DashboardsPanel engagementId={engagementId} />;
    case "monitoring":
      return <MonitoringPanel engagementId={engagementId} />;
    case "governance":
      return <GovernancePanel engagementId={engagementId} initialTab={initialTab} />;
  }
}

export default async function WorkspaceSectionPage({
  params,
  searchParams,
}: {
  params: Promise<{ engagementId: string; section: string }>;
  searchParams?: Promise<{ tab?: string; subtab?: string }>;
}) {
  const { engagementId, section } = await params;
  const known = WORKSPACE_SECTIONS.some((s) => s.key === section);
  if (!known) notFound();
  // The governance `?tab=` deep link (e.g. `?tab=signoff` from the workspace
  // home's sign-off card); unknown values fall back to the audit trail.
  // The same `?tab=` carries the search surface (`?tab=query|notebooks`, from
  // the sidebar's "New query" / "New notebook") and the catalog view
  // (`?tab=governed&subtab=jobs`, from "New job").
  const query = await searchParams;
  const tab = query?.tab;
  return (
    <WorkspaceShell engagementId={engagementId}>
      {sectionPanel(
        section as WorkspaceSectionKey,
        engagementId,
        parseGovernanceTab(tab),
        tab,
        tab,
        query?.subtab,
      )}
    </WorkspaceShell>
  );
}
