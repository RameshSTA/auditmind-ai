import { CopilotPanel } from "@/components/CopilotPanel";

export default async function CopilotTab({
  params,
  searchParams,
}: {
  params: Promise<{ engagementId: string }>;
  searchParams: Promise<{ q?: string }>;
}) {
  const { engagementId } = await params;
  const { q } = await searchParams;
  return <CopilotPanel engagementId={engagementId} initialPrompt={q?.trim() || undefined} />;
}
