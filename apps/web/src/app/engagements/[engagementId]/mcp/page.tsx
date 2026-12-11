import { McpPanel } from "@/components/McpPanel";

export default async function McpTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  return <McpPanel engagementId={engagementId} />;
}
