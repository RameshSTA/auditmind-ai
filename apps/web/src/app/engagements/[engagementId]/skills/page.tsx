import { SkillsLibraryPanel } from "@/components/SkillsLibraryPanel";

export default async function SkillsTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  // Skills, hooks, compaction and subagents are behind the experimental flag, which must match
  // AGENT_EXPERIMENTAL_FEATURES_ENABLED on the agent service. Off by default, in which case the
  // API answers 404 and the panel would only show a broken list.
  if (process.env.AUDITMIND_EXPERIMENTAL_FEATURES !== "1") {
    return (
      <section className="p-6 text-sm text-neutral-600">
        <h2 className="mb-2 text-base font-medium text-neutral-900">Skills are switched off</h2>
        <p>
          The skills library, hooks and subagents are experimental. Set
          AUDITMIND_EXPERIMENTAL_FEATURES=1 on the web app and
          AGENT_EXPERIMENTAL_FEATURES_ENABLED=true on the agent service to turn them on.
        </p>
      </section>
    );
  }
  return <SkillsLibraryPanel engagementId={engagementId} />;
}
