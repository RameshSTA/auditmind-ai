import { XeroSyncPanel } from "@/components/XeroSyncPanel";

export default async function XeroSyncTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  return <XeroSyncPanel engagementId={engagementId} />;
}
